"""One chat turn, run the way every UI runs one.

`BaseUI` and `MultiUI` share no ancestor below `AnyUI`, so the turn sequence is
written once here: a sequence copied into two files cannot be kept in step.

The hosts differ in no step, only in *where* the turn's state and output live:
which conversation, which model, which status line, which surface receives the
answer. Every one of those is already answered by an `AnyUI` role — the session
role carries the model, the open conversation, the flags and the status line;
the display role carries the answer and the repaint — and `MultiUI` answers each
of them across its children. So this module reaches a role, never a child.

This sits beside `turn_snapshot.py` and `turn_hooks.py`: the snapshot taken
before a turn, the hooks around it, and the turn itself, one file each.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import TYPE_CHECKING, Any, Union, cast

from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.permission.state import (
    AgentMode,
    enter_agent_mode_scope,
    exit_agent_mode_scope,
    get_current_agent_mode,
    set_current_agent_mode,
)
from zrb.llm.contracts.shared.agent_state import current_answer_presenter
from zrb.llm.contracts.shared.goal_badge import refresh_goal_badge
from zrb.llm.contracts.util.spoken import shown_text
from zrb.llm.presentation.ui.base.paint_timing import paint_timing
from zrb.llm.presentation.ui.turn_snapshot import take_pre_turn_snapshot
from zrb.session.session import Session
from zrb.util.cli.style import stylize_muted
from zrb.util.contextvar_scope import scoped
from zrb.util.exception import exception_summary

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.contracts.types import UserContent
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.base.ui import BaseUI
    from zrb.llm.presentation.ui.multi.multi_ui import MultiUI
    from zrb.session.any_session import AnySession

    # The two UIs that run a turn, and nothing else: `AnyUI` does not promise
    # `last_result_data` or `confirm_tool_execution`, because a UI that never
    # runs a turn has no use for either.
    TurnHost = Union[BaseUI, MultiUI]


async def run_turn(
    ui: TurnHost,
    llm_task: LLMTask,
    user_message: str,
    attachments: "list[UserContent] | None" = None,
) -> None:
    """Run one turn on *ui* and settle its answer.

    A cancelled turn is announced and re-raised; a failed one is written down
    and absorbed, because the queue loop is the caller and it has to keep taking
    messages. Either way the UI leaves the turn with no answer carried over from
    the one before it, out of its thinking state, and with fresh system info.
    """
    _begin_turn(ui)
    presenter = _AnswerPresenter(ui)
    try:
        await _run_turn_steps(
            ui, llm_task, user_message, list(attachments or []), presenter
        )
    except asyncio.CancelledError:
        _report_incomplete_turn(ui, "\n[Cancelled]\n", presenter.has_presented)
        raise
    except Exception as e:
        header = f"\n[Error: {exception_summary(e)}]\n"
        _report_incomplete_turn(ui, header, presenter.has_presented)
    finally:
        await _end_turn(ui)


def create_turn_session(
    ui: TurnHost,
    user_message: str,
    attachments: "list[UserContent]",
) -> AnySession:
    """Build the session a turn runs in, named and modelled as *ui* is."""
    session_input = {
        "message": user_message,
        "session": ui.conversation_session_name or "default",
        "yolo": ui.yolo,
        "attachments": attachments,
        "model": ui.model,
    }
    shared_ctx = SharedContext(
        input=session_input,
        print_fn=ui.append_to_output,
        is_web_mode=True,
    )
    return Session(shared_ctx)


class _AnswerPresenter:
    """Shows a turn's answer on the UI as soon as the run has it.

    The Stop hooks run inside the run, so the caller's own append is reached
    only after them; a judge reading the turn for a long time must not hold the
    answer off the screen. `present` is that append, moved to where the text
    first exists. It sits here rather than under `append_answer` because every
    UI that draws an answer overrides that method, so a probe there would
    report on none of them.

    A blocking Stop hook re-runs the turn, and the next round presents its own
    replacement the same way. A side-effect continuation, whose output the
    engine will not return, is never handed here.
    """

    def __init__(self, ui: TurnHost) -> None:
        self._ui = ui
        self.has_presented = False

    def present(self, answer: str) -> None:
        # Committed provisionally so a reader of `last_output` sees the answer
        # while the hooks run; the turn settles it afterwards.
        self._ui.last_result_data = answer
        self._ui.append_to_output("\n")
        # The answer keeps its `<spoken>` markers for speech; the surface
        # shows the whole reply without them.
        shown = shown_text(answer)
        paint_timing.note_answer_appended(len(shown))
        self._ui.display.append_answer(shown)
        self.has_presented = True


def _begin_turn(ui: TurnHost) -> None:
    # A fresh turn has no answer yet: a failure must not leave `last_output`
    # answering with the previous turn's reply.
    ui.last_result_data = None
    ui.end_tool_call()
    ui.set_thinking(True)
    # A goal outlives the process that wrote it, so a restarted session may
    # hold one this badge has never seen.
    refresh_goal_badge(ui.conversation_session_name, ui=ui)


async def _run_turn_steps(
    ui: TurnHost,
    llm_task: LLMTask,
    user_message: str,
    attachments: "list[UserContent]",
    presenter: _AnswerPresenter,
) -> None:
    timestamp = datetime.now().strftime("%H:%M")
    await take_pre_turn_snapshot(
        ui.snapshot_manager,
        ui.history_manager,
        ui.conversation_session_name,
        user_message,
        timestamp,
    )
    ui.append_to_output(f"\n🤖 {timestamp} >>\n")
    session = create_turn_session(ui, user_message, attachments)
    ui.append_to_output(stylize_muted("\n  🔢 Streaming response..."))
    result_data = await _execute_turn_task(ui, llm_task, session, presenter.present)
    _settle_answer(ui, result_data, presenter)
    conversation = ui.conversation
    if conversation is not None:
        conversation.schedule_auto_name(user_message)


def _settle_answer(
    ui: TurnHost, result_data: object, presenter: _AnswerPresenter
) -> None:
    if not isinstance(result_data, str):
        ui.last_result_data = None
        return
    ui.last_result_data = result_data
    if not presenter.has_presented:
        presenter.present(result_data)


async def _end_turn(ui: TurnHost) -> None:
    ui.set_thinking(False, repaint=False)
    refresh_goal_badge(ui.conversation_session_name, ui=ui)
    await ui.session.update_system_info()
    ui.display.invalidate_ui()


async def _execute_turn_task(
    ui: TurnHost,
    llm_task: LLMTask,
    session: AnySession,
    present_answer: Callable[[str], None],
) -> object:
    """Run *llm_task* inside a turn-local agent-mode scope and sync the plan badge."""
    mode_token, parent_mode_state = enter_agent_mode_scope()
    try:
        set_current_agent_mode(
            AgentMode.PLAN if ui.plan_mode_active else AgentMode.BUILD
        )
        llm_task.set_ui(ui)
        llm_task.tool_confirmation = cast(Any, ui.confirm_tool_execution)
        with scoped(current_answer_presenter, present_answer):
            result_data = await llm_task.async_run(session)
    finally:
        exit_agent_mode_scope(mode_token, parent_mode_state)
    ui.plan_mode_active = get_current_agent_mode() == AgentMode.PLAN
    return result_data


def _report_incomplete_turn(ui: TurnHost, header: str, presented: bool) -> None:
    """Clear any provisional answer and announce why the turn did not complete."""
    ui.last_result_data = None
    ui.append_to_output(header)
    if presented:
        ui.append_to_output("[The provisional answer above was not completed.]\n")
