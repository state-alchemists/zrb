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
    from zrb.llm.engine.agent.types import UserContent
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
    attachments = list(attachments or [])
    # A fresh turn has no answer yet: a failure must not leave `last_output`
    # answering with the previous turn's reply.
    ui.last_result_data = None
    # Clear a stale running-tool timer left by a cancelled turn.
    ui.end_tool_call()
    ui.set_thinking(True)
    # A goal outlives the process that wrote it, so a session restarted
    # mid-contract has one this badge has never seen. Reading it costs a dict
    # lookup once the store is loaded, and it is the turn's first moment when
    # the session name is settled.
    refresh_goal_badge(ui.conversation_session_name, ui=ui)
    presented = False

    def draw_answer(answer: str) -> None:
        """Show the answer as soon as the run has it, ahead of its Stop hooks.

        The hooks run inside the run, so the caller's own append is reached
        only after them; a judge reading the turn for a long time must not hold
        the answer off the screen. This is that append, moved to where the text
        first exists.

        Not under `append_answer`: every UI that draws one overrides that
        method and the terminal one does, so a probe there would report on none
        of them. The provisional result is committed here so a reader of
        `last_output` sees the answer while the hooks run; the turn settles it
        below.

        A blocking Stop hook re-runs the turn, and the next round draws its own
        replacement the same way. A side-effect continuation, whose output the
        engine will not return, is never handed here.
        """
        nonlocal presented
        ui.last_result_data = answer
        ui.append_to_output("\n")
        # The answer keeps its `<spoken>` markers for speech; the surface
        # shows the whole reply without them.
        shown = shown_text(answer)
        paint_timing.note_answer_appended(len(shown))
        ui.display.append_answer(shown)
        presented = True

    try:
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
        # The agent inherits the mode `/plan` left on the UI. The turn-local
        # scope keeps this run's mode off the process-wide state, so two
        # interleaved turns cannot inherit each other's; closing it copies the
        # run's final mode back for the badge below.
        mode_token, parent_mode_state = enter_agent_mode_scope()
        try:
            set_current_agent_mode(
                AgentMode.PLAN if ui.plan_mode_active else AgentMode.BUILD
            )
            llm_task.set_ui(ui)
            llm_task.tool_confirmation = cast(Any, ui.confirm_tool_execution)
            with scoped(current_answer_presenter, draw_answer):
                result_data = await llm_task.async_run(session)
        finally:
            exit_agent_mode_scope(mode_token, parent_mode_state)
        # Tools like EnterPlanMode change the mode in-run; keep the badge in step.
        ui.plan_mode_active = get_current_agent_mode() == AgentMode.PLAN
        # The run's answer settles the field even when a round already
        # presented a different string: a non-replacing extension returns an
        # earlier answer, and the last drawn round is only its acknowledgement.
        if isinstance(result_data, str):
            ui.last_result_data = result_data
            if not presented:
                draw_answer(result_data)
        else:
            ui.last_result_data = None
        conversation = ui.conversation
        if conversation is not None:
            conversation.schedule_auto_name(user_message)
    except asyncio.CancelledError:
        # The final answer never arrived; do not let an intermediate round
        # stand in for a completed turn.
        ui.last_result_data = None
        ui.append_to_output("\n[Cancelled]\n")
        if presented:
            ui.append_to_output("[The provisional answer above was not completed.]\n")
        raise
    except Exception as e:
        ui.last_result_data = None
        ui.append_to_output(f"\n[Error: {exception_summary(e)}]\n")
        if presented:
            ui.append_to_output("[The provisional answer above was not completed.]\n")
    finally:
        # Flag, then system info, then repaint, so the status bar never paints
        # a stale value.
        ui.set_thinking(False, repaint=False)
        # The finish gate charges its round inside the run, in a pool thread
        # whose context carries no UI, so the badge cannot hear about it there.
        # Read the store back here, on the thread that owns the screen, or the
        # badge goes on naming the round before the one the turn used.
        refresh_goal_badge(ui.conversation_session_name, ui=ui)
        await ui.session.update_system_info()
        ui.display.invalidate_ui()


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
