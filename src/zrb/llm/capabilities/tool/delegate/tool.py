"""Factory for the DelegateToAgent tool."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Annotated

from pydantic import BeforeValidator, Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.delegate import runner
from zrb.llm.capabilities.tool.delegate.background import start_background_run
from zrb.llm.capabilities.tool.delegate.fan_out import (
    FAN_OUT_LABEL,
    get_batch_spec_error,
    run_parallel_delegations,
    run_parallel_outcome,
    run_single_delegation,
)
from zrb.llm.capabilities.tool.delegate.roster import (
    agent_not_found_message,
    agent_roster_doc,
)
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import (
    get_current_tool_session,
    get_session_ownership_key,
)
from zrb.llm.contracts.shared.delegation_api import default_sub_agent_manager
from zrb.llm.presentation.ui.buffered.ui import BufferedUI
from zrb.llm.presentation.ui.fallback.resolution import resolve_ui

if TYPE_CHECKING:
    from zrb.llm.contracts.shared.delegation_api import SubAgentManagerAPI


def _as_string_list(value: object) -> object:
    """A `non_goals` the model sent as text, read as the array it meant.

    Models write the array as a string (`"[\"a\", \"b\"]"`), and a string left
    unclosed swallows every argument after it. The leading array is kept and
    anything after it dropped, so the call then fails on whatever it lost with
    a missing-argument error instead of a validation dump that echoes the whole
    call. Text that is not an array is one limit, an empty one none.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed, _ = json.JSONDecoder().raw_decode(text)
        except ValueError:
            return [text]
        if isinstance(parsed, list):
            return parsed
    return [text]


def create_delegate_to_agent_tool(
    sub_agent_manager: SubAgentManagerAPI | None = None,
):
    if sub_agent_manager is None:
        sub_agent_manager = default_sub_agent_manager()
    agent_doc_section = agent_roster_doc(sub_agent_manager)

    @requires_purpose
    async def delegate_to_agent(
        agent_name: Annotated[
            str,
            Field(
                description=(
                    "Name of the sub-agent to delegate to (see AVAILABLE AGENTS "
                    "in this tool's description)."
                )
            ),
        ] = "",
        deliverable: Annotated[
            str,
            Field(
                description=(
                    "Concrete artifact that must exist on return — name the "
                    "file, function, or decision."
                )
            ),
        ] = "",
        task: Annotated[
            str,
            Field(
                description=(
                    "How to produce the deliverable — reference exact files, "
                    "line numbers, or commands when known."
                )
            ),
        ] = "",
        # `= []` is safe (pydantic copies mutable defaults) and keeps the
        # schema free of an anyOf-null union.
        non_goals: Annotated[
            list[str],
            BeforeValidator(_as_string_list),
            Field(
                description=(
                    "Things the sub-agent must NOT do (scope clamp). Pass [] "
                    "only when certain."
                )
            ),
        ] = [],  # noqa: B006
        additional_context: Annotated[
            str,
            Field(
                description=(
                    "Extra background the sub-agent needs that doesn't belong "
                    "in deliverable/task/non_goals."
                )
            ),
        ] = "",
        background: Annotated[
            bool,
            Field(
                description=(
                    "True starts the work and returns a handle immediately "
                    "instead of waiting; collect it later with "
                    "GetDelegationResult(handle). Use it for work long enough "
                    "that you would otherwise sit idle. A fan-out passed with "
                    "background=True returns one handle for the whole batch."
                )
            ),
        ] = False,
        tasks: Annotated[
            list[dict[str, object]],
            Field(
                description=(
                    "Fan out: a list of task dicts (agent_name, deliverable, "
                    "task, non_goals as required keys; additional_context, "
                    "isolate_worktree optional) to run concurrently in one "
                    "call. When non-empty, the flat args above are ignored."
                )
            ),
        ] = [],  # noqa: B006
        purpose: Purpose = "",
    ) -> str:
        return await _execute_delegation(
            sub_agent_manager=sub_agent_manager,
            agent_name=agent_name,
            deliverable=deliverable,
            task=task,
            non_goals=non_goals,
            additional_context=additional_context,
            background=background,
            tasks=tasks,
        )

    setattr(delegate_to_agent, "zrb_is_delegate_tool", True)
    delegate_to_agent.__name__ = "DelegateToAgent"
    delegate_to_agent.__doc__ = _format_delegate_tool_doc(agent_doc_section)
    tag(delegate_to_agent, Capability.DELEGATE)
    return delegate_to_agent


async def _execute_delegation(
    *,
    sub_agent_manager: SubAgentManagerAPI,
    agent_name: str,
    deliverable: str,
    task: str,
    non_goals: list[str],
    additional_context: str,
    background: bool,
    tasks: list[dict[str, object]],
) -> str:
    if tasks:
        if background:
            return _launch_background_batch(tasks, sub_agent_manager)
        return await run_parallel_delegations(tasks, sub_agent_manager)
    missing = _find_missing_single_task_args(agent_name, deliverable, task)
    if missing:
        return (
            f"Error: missing required args: {missing}. "
            "[SYSTEM SUGGESTION]: provide agent_name, deliverable, and task "
            "(non_goals defaults to []), or pass tasks=[...] to fan out. A "
            "quote left open in an earlier argument swallows the arguments "
            "after it. DelegateToAgent only starts work: to collect a "
            "background run, call GetDelegationResult(handle)."
        )
    if background:
        if not sub_agent_manager.get_agent_definition(agent_name):
            return agent_not_found_message(agent_name, sub_agent_manager)
        return _launch_background_single(
            agent_name,
            deliverable,
            non_goals,
            task,
            additional_context,
            sub_agent_manager,
        )
    return await run_single_delegation(
        agent_name=agent_name,
        deliverable=deliverable,
        non_goals=non_goals,
        task=task,
        additional_context=additional_context,
        sub_agent_manager=sub_agent_manager,
        buffered_ui=_create_buffered_ui(),
    )


def _create_buffered_ui() -> BufferedUI:
    return BufferedUI(
        resolve_ui(get_current_ui()),
        session_id=get_session_ownership_key(get_current_tool_session()),
    )


def _find_missing_single_task_args(
    agent_name: str, deliverable: str, task: str
) -> list[str]:
    """Return required single-task argument names that were omitted or empty."""
    return [
        name
        for name, value in (
            ("agent_name", agent_name),
            ("deliverable", deliverable),
            ("task", task),
        )
        if not value
    ]


def _launch_background_batch(
    tasks: list[dict[str, object]],
    sub_agent_manager: SubAgentManagerAPI,
) -> str:
    """Validate and launch a fan-out batch under a single background handle."""
    error = get_batch_spec_error(tasks)
    if error is not None:
        return error
    return start_background_run(
        FAN_OUT_LABEL,
        lambda ui: run_parallel_outcome(
            lambda: run_parallel_delegations(
                tasks,
                sub_agent_manager,
                parent_ui=ui,
                detached=True,
            )
        ),
    )


def _launch_background_single(
    agent_name: str,
    deliverable: str,
    non_goals: list[str],
    task: str,
    additional_context: str,
    sub_agent_manager: SubAgentManagerAPI,
) -> str:
    """Launch a single sub-agent task in the background registry."""
    return start_background_run(
        agent_name,
        lambda ui: runner.run_agent_task(
            agent_name=agent_name,
            deliverable=deliverable,
            non_goals=non_goals,
            task=task,
            additional_context=additional_context,
            sub_agent_manager=sub_agent_manager,
            ui=ui,
            yolo=None,
        ),
    )


def _format_delegate_tool_doc(agent_doc_section: str) -> str:
    """Build the model-facing docstring for ``DelegateToAgent``."""
    return (
        "Delegates a task to a named subagent for isolated execution.\n\n"
        "The envelope is the contract — a vague envelope comes back vague; "
        "see each parameter's own description.\n\n"
        "WHEN TO DELEGATE: fan out when the units are separable and any of these "
        "holds — they can run in parallel, the result wants a fresh context (a diff "
        "or a claim checked cold), or there are three or more with a deliverable "
        "each. Inline when it is one voice, one decision, one file, or a chain where "
        "each step needs the last; free context is never a reason to keep a "
        "separable unit.\n\n"
        "Give every unit the same envelope — the deliverable named as an artifact "
        "that must exist on return, the exact refs or commands to read, non_goals — "
        "and state its budget in additional_context: the rounds or minutes it gets, "
        "and an early SendMessageToParent summary rather than running out silently, "
        "since a kill returns no report. A lane that outlives its usefulness costs "
        "more than the work it saved. Send them as one tasks=[...] batch in a "
        "single background=true call, not one call per unit. A sub-agent's report is "
        "a lead, not a conclusion: reproduce the finding that decides the verdict "
        "with one command of your own. For a comparative deliverable, set the axes "
        "yourself and give every unit the same list — reports built on different "
        "frames cannot be reconciled. Read-only units may share the working "
        "tree.\n\n"
        "Use isolate_worktree: true only for concurrent units that may write the "
        "same files: an isolated worktree keeps its branch unmerged for you to "
        "review, so a single writing unit shares the tree and its change lands where "
        "you can use it. The worktree is removed if the task leaves it clean, and its "
        "path is reported if not, so you can review and merge it manually.\n\n"
        "A detached run inherits your permissions and yolo setting, and its tool "
        "calls that need approval queue behind the current prompt; "
        "GetDelegationResult(handle) reports 'still running' until it settles.\n\n"
        f"AVAILABLE AGENTS:\n{agent_doc_section}"
    )
