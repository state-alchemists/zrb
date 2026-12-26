import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.runner.chat.http_ui import create_http_ui_factory


@pytest.fixture
def mock_deps():
    session_manager = MagicMock()
    session_manager.broadcast = AsyncMock()
    approval_channel = MagicMock()

    factory = create_http_ui_factory(
        session_manager=session_manager,
        session_id="test-id",
        session_name="test-session",
        approval_channel=approval_channel,
    )

    ctx = MagicMock()
    llm_task = MagicMock()
    history_manager = MagicMock()

    ui = factory(
        ctx=ctx,
        llm_task=llm_task,
        history_manager=history_manager,
        ui_commands=None,
        initial_message=None,
        initial_conversation_name=None,
        initial_yolo=False,
        initial_attachments=None,
    )

    return ui, session_manager, approval_channel


@pytest.mark.asyncio
async def test_http_ui_print_and_input(mock_deps):
    ui, session_manager, _ = mock_deps

    await ui.print("hello", kind="text")
    session_manager.broadcast.assert_called_with("test-id", "hello", kind="text")

    ui.handle_incoming_message("user input")
    res = await ui.get_input("Please enter:")

    assert res == "user input"
    session_manager.broadcast.assert_any_call("test-id", "❓ Please enter:")


@pytest.mark.asyncio
async def test_http_ui_confirm_tool_execution(mock_deps):
    ui, _, approval_channel = mock_deps

    mock_call = MagicMock()
    mock_call.tool_name = "test_tool"
    mock_call.args = {"key": "val"}
    mock_call.tool_call_id = "123"

    channel_result = MagicMock()
    channel_result.to_pydantic_result.return_value = "Approved"
    approval_channel.request_approval = AsyncMock(return_value=channel_result)

    # confirm_tool_execution is part of the UI protocol for tool use
    res = await ui.confirm_tool_execution(mock_call)

    assert res == "Approved"
    approval_channel.request_approval.assert_called_once()


@pytest.mark.asyncio
async def test_http_ui_run_async_logic(mock_deps):
    ui, _, _ = mock_deps
    # The answer a finished turn leaves behind, as the display reports it; a
    # backend reading it off the UI object itself would get "" here.
    ui.last_result_data = "Done"

    res = await ui.run_async()

    assert res == "Done"


def test_create_http_ui_factory_with_commands():
    session_manager = MagicMock()
    approval_channel = MagicMock()
    factory = create_http_ui_factory(
        session_manager, "id", "test-session", approval_channel
    )

    ui_commands = {"exit": ["/leave"]}

    ui = factory(
        ctx=MagicMock(),
        llm_task=MagicMock(),
        history_manager=MagicMock(),
        ui_commands=ui_commands,
        initial_message=None,
        initial_conversation_name=None,
        initial_yolo=True,
        initial_attachments=None,
    )

    assert ui is not None


@pytest.mark.asyncio
async def test_print_streaming_then_text_both_broadcast(mock_deps):
    """A `text` print right after a `streaming` print broadcasts too."""
    ui, session_manager, _ = mock_deps
    session_manager.broadcast.reset_mock()
    await ui.print("partial chunk", kind="streaming")
    await ui.print("more text", kind="text")
    kinds = [c.kwargs.get("kind") for c in session_manager.broadcast.call_args_list]
    assert kinds == ["streaming", "text"]


@pytest.mark.asyncio
async def test_append_markdown_broadcasts_raw_text_as_markdown_kind(mock_deps):
    """append_markdown sends the raw markdown source for the browser to render."""
    ui, session_manager, _ = mock_deps
    session_manager.broadcast.reset_mock()

    ui.append_markdown("# Title\n\n$x^2$")

    # append_to_output schedules print() as a task; let it run.
    await asyncio.sleep(0)
    session_manager.broadcast.assert_called_once_with(
        "test-id", "# Title\n\n$x^2$\n", kind="markdown"
    )


@pytest.mark.asyncio
async def test_run_async_propagates_cancellation():
    """If `_run_loop` is cancelled, `run_async` re-raises CancelledError."""
    session_manager = MagicMock()
    session_manager.broadcast = AsyncMock()
    approval_channel = MagicMock()
    factory = create_http_ui_factory(
        session_manager, "test-id", "test-session", approval_channel
    )
    ui = factory(
        ctx=MagicMock(),
        llm_task=MagicMock(),
        history_manager=MagicMock(),
        ui_commands=None,
        initial_message=None,
        initial_conversation_name=None,
        initial_yolo=False,
        initial_attachments=None,
    )

    with patch.object(
        ui, "_run_loop", new=AsyncMock(side_effect=asyncio.CancelledError())
    ):
        with pytest.raises(asyncio.CancelledError):
            await ui.run_async()


@pytest.mark.asyncio
async def test_start_event_loop_is_noop():
    """start_event_loop is intentionally a no-op for HTTPUI."""
    session_manager = MagicMock()
    approval_channel = MagicMock()
    factory = create_http_ui_factory(
        session_manager, "test-id", "test-session", approval_channel
    )
    ui = factory(
        ctx=MagicMock(),
        llm_task=MagicMock(),
        history_manager=MagicMock(),
        ui_commands=None,
        initial_message=None,
        initial_conversation_name=None,
        initial_yolo=False,
        initial_attachments=None,
    )
    # Should return immediately, no exception
    await ui.start_event_loop()


@pytest.mark.asyncio
async def test_a_blocked_get_input_reports_that_it_waits_for_an_answer(mock_deps):
    """The route asks the UI whether a question waits; the flag must be the real one."""
    ui, _, _ = mock_deps

    asking = asyncio.create_task(ui.get_input("Which?"))
    await asyncio.sleep(0.01)
    assert ui.input.is_waiting_for_answer is True

    ui.input.submit_answer("this one")
    assert await asking == "this one"
    assert ui.input.is_waiting_for_answer is False


def test_the_factory_binds_its_ui_to_the_session():
    from zrb.runner.chat.chat_session_manager import ChatSession

    session = ChatSession(session_id="test-id", session_name="test-session")
    session_manager = MagicMock()
    session_manager.get_session.return_value = session
    factory = create_http_ui_factory(
        session_manager=session_manager,
        session_id="test-id",
        session_name="test-session",
        approval_channel=MagicMock(),
    )

    ui = factory(
        ctx=MagicMock(),
        llm_task=MagicMock(),
        history_manager=MagicMock(),
        ui_commands=None,
        initial_message=None,
        initial_conversation_name=None,
        initial_yolo=False,
        initial_attachments=None,
    )

    assert session.chat_ui is ui


@pytest.mark.asyncio
async def test_a_tool_row_is_broadcast_with_its_full_form(mock_deps):
    """The page expands a tool row on click, the way Ctrl+O does in the CLI."""
    ui, session_manager, _ = mock_deps
    session_manager.broadcast.reset_mock()

    ui.record_tool_call_block("🧰 c1 | Read {path: a}", "🧰 c1 | Read {path: a, n: 9}")

    await asyncio.sleep(0)
    session_manager.broadcast.assert_called_once_with(
        "test-id",
        "🧰 c1 | Read {path: a}",
        kind="tool_call",
        detail="🧰 c1 | Read {path: a, n: 9}",
    )


@pytest.mark.asyncio
async def test_a_tool_row_keeps_its_place_among_printed_lines(mock_deps):
    ui, session_manager, _ = mock_deps
    session_manager.broadcast.reset_mock()

    ui.append_to_output("before", kind="text")
    ui.record_tool_call_block("short", "long")
    ui.append_to_output("after", kind="text")

    await asyncio.sleep(0)
    texts = [c.args[1] for c in session_manager.broadcast.call_args_list]
    assert texts == ["before\n", "short", "after\n"]
