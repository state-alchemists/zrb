"""The `zrb llm system-prompt` task: print the prompt a chat turn would send.

The composed prompt is what zrb hands a model as its instructions — the sections
`LLM_INCLUDE_SECTIONS` names, in order, with every override, registry prompt and
middleware replayed over them. This command runs that same composition and
writes the result out, so a model that takes a system-prompt *file* can be given
the whole agent rather than a hand-written fragment of it.

Nothing here re-implements the composition: it composes the chat task's own
prompt manager, and `resolve_system_prompt` is the function every run goes
through, so what is printed is what a turn would send.

Written straight to stdout, with no task prefix and no colour: the point of the
command is a file something else reads (`> prompt.md`). The action returns
nothing, because the runner prints a task's return value too and the file would
then hold the prompt twice.
"""

import sys
from typing import cast

from zrb.builtin.group import llm_group
from zrb.context.any_context import AnyContext
from zrb.input.str_input import StrInput
from zrb.task.make_task import make_task


@make_task(
    name="system-prompt",
    input=[
        StrInput(
            name="model",
            description="Model the prompt is composed for (default: the configured one)",
            allow_empty=True,
            always_prompt=False,
        ),
    ],
    description="📜 Print the system prompt the assistant would be given",
    group=llm_group,
)
def system_prompt(ctx: AnyContext) -> None:
    # lazy: zrb internal (heavy via transitive)
    from zrb.builtin.llm.chat import llm_chat
    from zrb.llm.orchestration.task.shared_getters import (
        resolve_model,
        resolve_system_prompt,
    )

    # The chat task's own manager, not a fresh one: an init script that appends a
    # prompt to it (`llm_chat.prompt_manager.append_prompt(...)`) is part of what
    # a turn sends, and a manager built here would miss it.
    manager = llm_chat.prompt_manager
    # Resolved the way a chat resolves it — `resolve_model` runs the configured
    # renderer and getter hooks — because the profile section and the
    # model-specific system context follow the resolved model, not the name typed
    # on the command line. It is the chat task's manager, so the model goes back
    # afterwards: a chat in the same process must not inherit this inspection's.
    previous_model = manager.model
    # `--model` if given, else the chat task's own model attribute — the field a
    # chat run resolves, which a deployment may have pinned. Only when that is
    # empty too does the configured default answer.
    manager.model = resolve_model(ctx, ctx.input.model or llm_chat.model)
    try:
        prompt = resolve_system_prompt(_inspection_context(ctx), manager)
    finally:
        manager.model = previous_model
    sys.stdout.write(prompt if prompt.endswith("\n") else f"{prompt}\n")
    sys.stdout.flush()


def _inspection_context(ctx: AnyContext) -> AnyContext:
    """The live context with an `input` that answers any name with an empty string.

    A middleware appended to the chat manager may read the turn's inputs
    (`ctx.input.message`). There is no turn here, so such a read answers empty
    instead of raising `AttributeError` and taking the command down. Everything
    else — `log`, `print`, `env` — is the task's own context, unchanged.
    """

    class InspectionInput:
        """Reads and attribute lookups behave like the real input; unknowns read empty."""

        def __getattr__(self, name: str) -> object:
            return getattr(ctx.input, name, "")

        def __getitem__(self, key: str) -> object:
            try:
                return ctx.input[key]
            except (KeyError, IndexError, TypeError):
                return ""

        def get(self, key: str, default: object = "") -> object:
            try:
                return self[key]
            except (KeyError, IndexError, TypeError):
                return default

        def __iter__(self):
            return iter(self._keys())

        def __contains__(self, key: object) -> bool:
            return key in self._keys()

        def __len__(self) -> int:
            return len(self._keys())

        def _keys(self) -> list[object]:
            return list(getattr(ctx.input, "keys", list)())

    class InspectionContext:
        input = InspectionInput()

        def __getattr__(self, name: str) -> object:
            return getattr(ctx, name)

    return cast(AnyContext, InspectionContext())
