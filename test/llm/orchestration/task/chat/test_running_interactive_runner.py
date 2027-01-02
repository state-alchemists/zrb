"""An interactive run with nothing to present itself through."""

from unittest.mock import MagicMock

import pytest

from zrb.llm.contracts.shared import session_presentation
from zrb.llm.orchestration.task.chat.running import ChatRunning
from zrb.llm.presentation.ui import session as ui_session


class _ChatTask:
    """The state `run_interactive_session` would read off `LLMChatTask`."""

    custom_commands: list = []


@pytest.mark.asyncio
async def test_an_interactive_run_with_no_runner_says_so(monkeypatch):
    monkeypatch.setattr(session_presentation, "_runner", None)

    with pytest.raises(RuntimeError, match="No interactive session runner") as error:
        await ChatRunning(_ChatTask()).run_interactive_session(  # type: ignore[arg-type]
            ctx=MagicMock(),
            llm_task_core=MagicMock(),
            history_manager=MagicMock(),
            ui_commands={},
            initial_message=None,
            initial_conversation_name="sess1",
            initial_yolo=False,
            initial_attachments=[],
        )

    # The message names the fix, and the names it gives are real.
    message = str(error.value)
    assert "register_interactive_runner(run_interactive_session)" in message
    assert hasattr(session_presentation, "register_interactive_runner")
    assert "interactive=False" in message
    assert hasattr(ui_session, "run_interactive_session")


@pytest.mark.asyncio
async def test_the_memory_replay_runs_before_the_session_presents_itself(
    monkeypatch,
):
    """The first prompt's memory block must already hold what the replay wrote."""
    from zrb.llm.orchestration.task.chat import running

    order: list[str] = []

    async def replay(manager, on_start=None):
        order.append("replay")
        on_start(2)
        return 2

    async def runner(*args, **kwargs):
        order.append("session")
        return "done"

    monkeypatch.setattr(running, "replay_memory_reviews", replay)
    monkeypatch.setattr(session_presentation, "_runner", runner)
    task = _ChatTask()
    task.active_hook_manager = MagicMock()  # type: ignore[attr-defined]
    ctx = MagicMock()

    result = await ChatRunning(task).run_interactive_session(  # type: ignore[arg-type]
        ctx=ctx,
        llm_task_core=MagicMock(),
        history_manager=MagicMock(),
        ui_commands={},
        initial_message=None,
        initial_conversation_name="sess1",
        initial_yolo=False,
        initial_attachments=[],
    )

    assert result == "done"
    assert order == ["replay", "session"]
    assert "Reviewing up to 2 turn(s)" in ctx.print.call_args.args[0]
