"""`LLMChatTask` session runners: drive a built inner `LLMTask` either as a
one-shot run or through an interactive UI.

The interactive half is presentation work — it assembles a UI, runs its loop
and reads its display — and lives in `zrb.llm.presentation.ui.session`. `ChatRunning` asks
`shared/session_presentation.py` for it and keeps the one-shot half here, which
needs no UI beyond the ones already attached.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.hook.builtin.memory_reviewer import replay_memory_reviews
from zrb.llm.contracts.memory import retention
from zrb.llm.contracts.shared.feature_config import bound_session_ui
from zrb.llm.contracts.shared.session_presentation import get_interactive_runner
from zrb.llm.contracts.util.spoken import shown_text
from zrb.llm.orchestration.custom_command.message_expansion import expand_message
from zrb.llm.orchestration.custom_command.resolver import resolve_custom_commands
from zrb.llm.orchestration.task.chat.conversation_wiring import resolve_ui_factories
from zrb.llm.presentation.ui.fallback import (  # noqa: F401 — registers the runner
    interactive_runner,
)
from zrb.session.session import Session
from zrb.util.cli.style import stylize_muted

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import TypeAlias, TypedDict

    from zrb.context.any_context import AnyContext
    from zrb.llm.capabilities.history_manager.any_history_manager import (
        AnyHistoryManager,
    )
    from zrb.llm.contracts.types import UserContent
    from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.any_ui import AnyUI

    #: Builds the UI(s) a session runs through, from the session's own values.
    #: The interactive path also passes `custom_commands`, a ninth keyword
    #: (`docs/agent/custom-ui.md`, create_ui_factory), which a `Callable`
    #: spec cannot state as optional: a factory used in an interactive session
    #: must accept it.
    UIFactory: TypeAlias = Callable[
        [
            AnyContext,
            LLMTask,
            AnyHistoryManager,
            dict[str, list[str]],
            str | None,
            str,
            bool,
            list[UserContent],
        ],
        "AnyUI | list[AnyUI]",
    ]

    class SessionRunArgs(TypedDict):
        """What a session runner needs, named once.

        The facade's two delegators take these as keywords, so the names live
        here beside the implementation instead of being repeated there.
        """

        ctx: AnyContext
        llm_task_core: LLMTask
        history_manager: AnyHistoryManager
        ui_commands: dict[str, list[str]]
        initial_message: str | None
        initial_conversation_name: str
        initial_yolo: bool | frozenset[str]
        initial_attachments: list[UserContent]

    class InteractiveSessionRunArgs(SessionRunArgs, total=False):
        """`SessionRunArgs` plus the two knobs only the interactive loop has."""

        enable_rewind: bool
        snapshot_dir: str


class ChatRunning:
    """The one-shot session for LLMChatTask, and the interactive one's way in.

    A one-shot run needs no UI it was not given, so it lives here. An
    interactive run builds one, and that half is asked for from the
    presentation layer — see `run_interactive_session`.
    """

    def __init__(self, llm_chat_task: "LLMChatTask") -> None:
        self._llm_chat_task = llm_chat_task

    @property
    def llm_chat_task(self) -> "LLMChatTask":
        """The owning `LLMChatTask` this runner reads state from."""
        return self._llm_chat_task

    async def run_non_interactive_session(
        self,
        ctx: "AnyContext",
        llm_task_core: "LLMTask",
        history_manager: "AnyHistoryManager",
        ui_commands: dict[str, list[str]],
        initial_message: str | None,
        initial_conversation_name: str,
        initial_yolo: "bool | frozenset[str]",
        initial_attachments: "list[UserContent]",
    ) -> object:
        effective_message, reply = expand_message(
            initial_message, self._resolve_custom_commands()
        )
        if effective_message is None:
            # An action command ran in place of the turn.
            if reply:
                ctx.print(reply, plain=True)
            return reply

        # Factory-produced UIs (e.g. the web/SSE HTTPUI) become output sinks so
        # run_agent streams through them. Programmatic `uis` are already wired
        # in by `_create_llm_task_core`; factories need the core task instance.
        self._attach_ui_factories(
            ctx=ctx,
            llm_task_core=llm_task_core,
            history_manager=history_manager,
            ui_commands=ui_commands,
            initial_message=effective_message,
            initial_conversation_name=initial_conversation_name,
            initial_yolo=initial_yolo,
            initial_attachments=initial_attachments,
        )
        session = self._create_session(
            ctx,
            message=effective_message,
            conversation_name=initial_conversation_name,
            yolo=initial_yolo,
            attachments=initial_attachments,
        )
        result = await _run_under_session_ui(llm_task_core, session)
        if isinstance(result, str):
            _show_answer_on_uis(llm_task_core, result)
        ctx.xcom["__conversation_name__"] = initial_conversation_name
        return result

    async def run_interactive_session(
        self,
        ctx: "AnyContext",
        llm_task_core: "LLMTask",
        history_manager: "AnyHistoryManager",
        ui_commands: dict[str, list[str]],
        initial_message: str | None,
        initial_conversation_name: str,
        initial_yolo: "bool | frozenset[str]",
        initial_attachments: "list[UserContent]",
        enable_rewind: bool = False,
        snapshot_dir: str = "",
    ) -> object:
        """Run the session through the UI the presentation layer assembles.

        Assembling that UI, and running its loop, is presentation work and
        lives in `zrb.llm.presentation.ui.session`; importing this module registers
        a stand-in for it (`presentation/ui/fallback/interactive_runner.py`). If
        something cleared it, a task asked to run interactively has no way to
        present itself, so it says that instead of running without the session
        loop.
        """
        runner = get_interactive_runner()
        if runner is None:
            raise RuntimeError(
                "No interactive session runner is registered, so this task has "
                "no UI to run its chat in. A chat task registers one when it "
                "loads, so something cleared it (`clear_interactive_runner`). "
                "Register it again before the task runs:\n"
                "    from zrb.llm.contracts.shared.session_presentation import "
                "register_interactive_runner\n"
                "    from zrb.llm.presentation.ui.session import "
                "run_interactive_session\n"
                "    register_interactive_runner(run_interactive_session)\n"
                "Or set `interactive=False` to run the message once, without a UI."
            )
        await self._replay_memory_reviews(ctx)
        return await runner(
            self._llm_chat_task,
            ctx=ctx,
            llm_task_core=llm_task_core,
            history_manager=history_manager,
            ui_commands=ui_commands,
            initial_message=initial_message,
            initial_conversation_name=initial_conversation_name,
            initial_yolo=initial_yolo,
            initial_attachments=initial_attachments,
            enable_rewind=enable_rewind,
            snapshot_dir=snapshot_dir,
        )

    async def _replay_memory_reviews(self, ctx: "AnyContext") -> None:
        """Review what earlier conversations left queued, before the first prompt.

        Here, not on `SessionStart`: that fires per run, and the first turn's
        memory block, and the week note it may write, both read the day's claim
        this replay can write. A quit no longer waits for its review, so this is
        where a review the quit cut is guaranteed to happen.
        """
        manager = self._llm_chat_task.active_hook_manager
        if manager is None:
            return

        def say_started(turns: int) -> None:
            ctx.print(
                stylize_muted(
                    f"Reviewing up to {turns} turn(s) an earlier conversation left for "
                    f"memory (up to {CFG.LLM_MEMORY_REVIEW_REPLAY_SECONDS}s)..."
                ),
                plain=True,
            )

        # Nothing here may keep the chat from starting, and nothing raises: a
        # queue that cannot be read is logged and left, and a reviewer that
        # fails returns a failed result, which leaves its turns queued.
        await asyncio.to_thread(retention.prune_receipts)
        await replay_memory_reviews(manager, say_started)

    def _attach_ui_factories(
        self,
        ctx: "AnyContext",
        llm_task_core: "LLMTask",
        history_manager: "AnyHistoryManager",
        ui_commands: dict[str, list[str]],
        initial_message: str | None,
        initial_conversation_name: str,
        initial_yolo: "bool | frozenset[str]",
        initial_attachments: "list[UserContent]",
    ) -> None:
        """Resolve the UI factories and attach the results to the core task."""
        for factory in resolve_ui_factories(self._llm_chat_task):
            factory_ui = factory(
                ctx=ctx,
                llm_task=llm_task_core,
                history_manager=history_manager,
                ui_commands=ui_commands,
                initial_message=initial_message,
                initial_conversation_name=initial_conversation_name,
                initial_yolo=initial_yolo,
                initial_attachments=initial_attachments,
            )
            for ui in factory_ui if isinstance(factory_ui, list) else [factory_ui]:
                llm_task_core.append_ui(ui)

    def _create_session(
        self,
        ctx: "AnyContext",
        *,
        message: str,
        conversation_name: str,
        yolo: "bool | frozenset[str]",
        attachments: "list[UserContent]",
    ) -> Session:
        session_input = {
            "message": message,
            "session": conversation_name,
            "yolo": bool(yolo),  # inner task uses dynamic_yolo; just pass bool
            "attachments": attachments,
            "model": self._llm_chat_task.get_model(ctx),
            "interactive": False,
        }
        return Session(SharedContext(input=session_input, print_fn=ctx.shared_print))

    def _resolve_custom_commands(self) -> list["AnyCustomCommand"]:
        """Resolve the custom commands, calling any callable factories."""
        return resolve_custom_commands(self._llm_chat_task.custom_commands)


async def _run_under_session_ui(llm_task_core: "LLMTask", session: Session) -> object:
    uis = llm_task_core.get_uis()
    # The first sink stands for the session; the web runner attaches one
    # HTTPUI, so there is no second to choose from.
    with bound_session_ui(uis[0] if uis else None):
        return await llm_task_core.async_run(session)


def _show_answer_on_uis(llm_task_core: "LLMTask", answer: str) -> None:
    """Finalize a one-shot answer on every UI, which `stream_ai_response` does
    for an interactive turn.

    The answer keeps its `<spoken>` markers for speech; a screen shows it
    without them.
    """
    shown = shown_text(answer)
    for ui in llm_task_core.get_uis():
        _append_shown_answer(ui, shown)


def _append_shown_answer(ui: "AnyUI", shown: str) -> None:
    """Put a finished turn's answer on *ui* through `append_answer`.

    `append_answer` is where a UI that lays a run's output out in a column puts
    the answer, so it lands where the streamed copy was; a UI that does not
    override it gets the text through `append_markdown`. Skipping it here
    would draw a non-interactive answer at the margin while the same answer in
    an interactive session sits in the column.
    """
    ui.display.append_answer(shown)
