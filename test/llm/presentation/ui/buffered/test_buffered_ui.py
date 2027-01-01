import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.presentation.ui.buffered.ui import BufferedUI


def test_buffered_ui_append_to_output():
    """Test BufferedUI buffers output correctly."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped, prefix="[AGENT] ")

    ui.append_to_output("Line 1")
    ui.append_to_output("Line 2")

    buffered = ui.get_buffered_output()
    assert "Line 1" in buffered
    assert "Line 2" in buffered
    # Nothing should be written to wrapped UI yet
    assert mock_wrapped.append_to_output.call_count == 0


def test_buffered_ui_flush_to_parent():
    """Test BufferedUI flush_to_parent with prefix."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped, prefix="[AGENT] ")

    ui.append_to_output("Line 1\nLine 2")
    ui.flush_to_parent()

    # Should have called append_to_output with prefixed content
    assert mock_wrapped.append_to_output.call_count == 1
    call_arg = mock_wrapped.append_to_output.call_args[0][0]
    assert "[AGENT]" in call_arg


def test_buffered_ui_clear_buffer():
    """Test BufferedUI clear_buffer clears output."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped, prefix="[AGENT] ")

    ui.append_to_output("Some content")
    assert "Some content" in ui.get_buffered_output()

    ui.clear_buffer()
    assert ui.get_buffered_output() == ""


@pytest.mark.asyncio
async def test_buffered_ui_ask_user():
    """Test BufferedUI ask_user forwards to parent with prefix."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    mock_wrapped.ask_user = AsyncMock(return_value="user response")
    ui = BufferedUI(mock_wrapped, prefix="[AGENT] ")

    result = await ui.ask_user("What should I do?")

    assert result == "user response"
    mock_wrapped.ask_user.assert_called_once()
    # Check prefix was added
    call_arg = mock_wrapped.ask_user.call_args[0][0]
    assert "[AGENT]" in call_arg
    assert "What should I do?" in call_arg


@pytest.mark.asyncio
async def test_buffered_ui_ask_user_no_prefix():
    """Test BufferedUI ask_user without prefix."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    mock_wrapped.ask_user = AsyncMock(return_value="response")
    ui = BufferedUI(mock_wrapped, prefix="")

    result = await ui.ask_user("Question?")

    assert result == "response"
    # No prefix should be added
    mock_wrapped.ask_user.assert_called_with("Question?", agent_id=None)


@pytest.mark.asyncio
async def test_buffered_ui_ask_user_does_not_flush_the_buffer():
    """Do not flush buffered output with the approval prompt."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    mock_wrapped.ask_user = AsyncMock(return_value="user response")
    ui = BufferedUI(mock_wrapped, prefix="[AGENT] ")
    ui.append_to_output("buffered search result")

    await ui.ask_user("Approve this?")

    # ask_user itself is the only call — no separate flush call beforehand.
    mock_wrapped.ask_user.assert_called_once()
    assert ui.get_buffered_output() == "buffered search result\n"


@pytest.mark.asyncio
async def test_buffered_ui_ask_user_choice_forwards_without_flushing():
    """Forward the approval prompt without flushing buffered output."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    mock_wrapped.picker.ask_user_choice = AsyncMock(return_value="option-a")
    ui = BufferedUI(mock_wrapped, prefix="[AGENT] ")
    ui.append_to_output("buffered line")

    spec = MagicMock()
    result = await ui.picker.ask_user_choice(spec)

    assert result == "option-a"
    mock_wrapped.picker.ask_user_choice.assert_awaited_once_with(spec, agent_id=None)
    mock_wrapped.append_to_output.assert_not_called()
    # The buffered content is untouched, still available for on-demand viewing.
    assert ui.get_buffered_output() == "buffered line\n"


@pytest.mark.asyncio
async def test_buffered_ui_ask_user_stamps_own_agent_id():
    """Pass this instance's agent id to the confirmation queue."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    mock_wrapped.ask_user = AsyncMock(return_value="user response")
    ui = BufferedUI(mock_wrapped)
    ui.set_activity_id("agent-123")

    await ui.ask_user("Approve?")

    assert mock_wrapped.ask_user.call_args.kwargs["agent_id"] == "agent-123"


@pytest.mark.asyncio
async def test_buffered_ui_ask_user_preserves_nested_agent_id():
    """Preserve the originating agent id through nested delegation."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    mock_wrapped.ask_user = AsyncMock(return_value="user response")
    ui = BufferedUI(mock_wrapped)
    ui.set_activity_id("intermediate-agent")

    await ui.ask_user("Approve?", agent_id="deepest-agent")

    assert mock_wrapped.ask_user.call_args.kwargs["agent_id"] == "deepest-agent"


@pytest.mark.asyncio
async def test_buffered_ui_ask_user_choice_stamps_own_agent_id():
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    mock_wrapped.picker.ask_user_choice = AsyncMock(return_value="option-a")
    ui = BufferedUI(mock_wrapped)
    ui.set_activity_id("agent-123")

    spec = MagicMock()
    await ui.picker.ask_user_choice(spec)

    assert (
        mock_wrapped.picker.ask_user_choice.call_args.kwargs["agent_id"] == "agent-123"
    )


@pytest.mark.asyncio
async def test_buffered_ui_shared_lock_does_not_block_sibling_enqueue():
    """A shared lock must not serialize sibling approval round-trips.

    Only the synchronous parent-transcript write may contend for the lock;
    each sibling must reach the shared confirmation queue independently.
    """

    class SlowWrappedUI:
        display = input = tools = property(lambda self: self)

        def __init__(self):
            self.calls = []
            self.futures = {}

        def append_to_output(self, *args, **kwargs):
            pass

        async def ask_user(self, prompt, agent_id=None):
            self.calls.append(agent_id)
            fut = asyncio.get_running_loop().create_future()
            self.futures[agent_id] = fut
            return await fut

    wrapped = SlowWrappedUI()
    lock = asyncio.Lock()
    ui_a = BufferedUI(wrapped, shared_lock=lock)
    ui_a.set_activity_id("a")
    ui_b = BufferedUI(wrapped, shared_lock=lock)
    ui_b.set_activity_id("b")

    task_a = asyncio.create_task(ui_a.ask_user("", output_to_parent="approve a?"))
    await asyncio.sleep(0.01)
    task_b = asyncio.create_task(ui_b.ask_user("", output_to_parent="approve b?"))
    await asyncio.sleep(0.01)

    # Both siblings reached the wrapped UI's ask_user -- neither blocked
    # waiting on the shared lock for the other's still-pending answer.
    assert set(wrapped.calls) == {"a", "b"}

    # The second sibling ("b") can be answered before the first ("a").
    wrapped.futures["b"].set_result("y")
    assert await task_b == "y"
    assert not task_a.done()

    wrapped.futures["a"].set_result("y")
    assert await task_a == "y"


@pytest.mark.asyncio
async def test_buffered_ui_run_interactive_command_forwards():
    """run_interactive_command passes straight through to the wrapped UI."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    mock_wrapped.run_interactive_command = AsyncMock(return_value="cmd-output")
    ui = BufferedUI(mock_wrapped)

    result = await ui.run_interactive_command("ls", shell=True)

    assert result == "cmd-output"
    mock_wrapped.run_interactive_command.assert_awaited_once_with("ls", True)


@pytest.mark.asyncio
async def test_buffered_ui_run_async_forwards():
    """run_async passes straight through to the wrapped UI."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    mock_wrapped.run_async = AsyncMock(return_value="async-result")
    ui = BufferedUI(mock_wrapped)

    result = await ui.run_async()

    assert result == "async-result"
    mock_wrapped.run_async.assert_awaited_once()


def test_buffered_ui_accumulate_usage_forwards_to_parent():
    """A sub-agent's token usage must reach the parent UI's session totals
    instead of being dropped -- otherwise the TUI's usage indicator never
    reflects delegated work."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped)
    usage = MagicMock()

    ui.session.accumulate_usage(usage)

    mock_wrapped.session.accumulate_usage.assert_called_once_with(usage)


def test_buffered_ui_accumulate_usage_drops_context_usage():
    """context_usage reports the *current window's* occupancy -- this
    sub-agent's window is not the parent's, so it must not be forwarded even
    when the caller supplies one."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped)
    usage = MagicMock()
    context_usage = MagicMock()

    ui.session.accumulate_usage(usage, context_usage)

    mock_wrapped.session.accumulate_usage.assert_called_once_with(usage)


def test_buffered_ui_accumulate_usage_noop_when_wrapped_never_implemented_it():
    """A wrapped UI that keeps no usage meter takes the declared no-op."""
    from zrb.llm.presentation.ui.fallback.std_ui import StdUI

    ui = BufferedUI(StdUI())

    ui.accumulate_usage(MagicMock())  # must not raise


def test_buffered_ui_flush_to_parent_without_prefix():
    """With no prefix, flush writes the raw buffered output verbatim."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped, prefix="")
    ui.append_to_output("raw line")

    ui.flush_to_parent()

    mock_wrapped.append_to_output.assert_called_once()
    assert mock_wrapped.append_to_output.call_args[0][0] == "raw line\n"


def test_buffered_ui_yolo_delegates_to_wrapped():
    """yolo reads through to the wrapped UI when it exposes the attribute."""

    class _Parent:
        input = tools = property(lambda self: self)
        yolo = True

    ui = BufferedUI(_Parent())
    assert ui.yolo is True


def test_buffered_ui_yolo_reports_the_wrapped_uis_state():
    """`yolo` reads the wrapped parent's value through the `AnyUI` contract."""
    parent = MagicMock()
    parent.input = parent.tools = parent
    parent.yolo = False
    assert BufferedUI(parent).yolo is False

    parent.yolo = frozenset({"Read"})
    assert BufferedUI(parent).yolo == frozenset({"Read"})


def test_buffered_ui_append_to_output_updates_activity_registry():
    """When an activity id is set, buffered writes also feed the activity panel."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped)
    ui.set_activity_id("agent-123")

    with patch("zrb.llm.presentation.ui.buffered.ui.agent_activity_registry") as reg:
        ui.append_to_output("line")

    reg.update.assert_called_once()
    assert reg.update.call_args[0][0] == "agent-123"


def test_buffered_ui_stream_to_parent_routes_into_own_buffer():
    """`stream_to_parent` stays in the sub-agent buffer and skips the parent."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped, prefix="[AGENT] ")
    ui.set_activity_id("agent-xyz")

    with patch("zrb.llm.presentation.ui.buffered.ui.agent_activity_registry") as reg:
        ui.stream_to_parent("first\nsecond")

    reg.update.assert_called_once()
    mock_wrapped.append_to_output.assert_not_called()
    assert ui.get_buffered_output() == "first\nsecond\n"


def test_buffered_ui_passes_its_session_id_to_activity_updates():
    """The session that started this delegation must scope
    every activity-registry update, so a process hosting multiple sessions
    doesn't bleed one session's activity into another's."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped, session_id="session-42")
    ui.set_activity_id("agent-123")

    with patch("zrb.llm.presentation.ui.buffered.ui.agent_activity_registry") as reg:
        ui.append_to_output("line")
        ui.stream_to_parent("status")

    assert reg.update.call_args_list[0].kwargs["session_id"] == "session-42"
    assert reg.update.call_args_list[1].kwargs["session_id"] == "session-42"


def test_buffered_ui_defaults_to_empty_session_id():
    """No session_id passed -> default bucket
    single-session behavior every existing caller relies on."""
    mock_wrapped = MagicMock()
    mock_wrapped.input = mock_wrapped.tools = mock_wrapped
    ui = BufferedUI(mock_wrapped)
    ui.set_activity_id("agent-123")

    with patch("zrb.llm.presentation.ui.buffered.ui.agent_activity_registry") as reg:
        ui.append_to_output("line")

    assert reg.update.call_args.kwargs["session_id"] == ""


def test_a_buffer_reports_the_conversation_of_the_ui_it_wraps():
    """A delegated run's tokens are spend on the chat that asked for it, and
    `/usage session` files a run by the name the UI reports."""
    parent = MagicMock()
    parent.input = parent.tools = parent
    parent.session.conversation_session_name = "calm-gate"

    assert BufferedUI(parent).session.conversation_session_name == "calm-gate"


def test_a_name_set_on_the_buffer_wins_and_never_renames_the_parent():
    parent = MagicMock()
    parent.input = parent.tools = parent
    parent.conversation_session_name = "calm-gate"
    ui = BufferedUI(parent)

    ui.conversation_session_name = "the-sub-agent"

    assert ui.conversation_session_name == "the-sub-agent"
    assert parent.conversation_session_name == "calm-gate"


@pytest.mark.asyncio
async def test_buffered_ui_wait_for_queued_message_ignores_parent_queue():
    """Parent queue messages cannot be delivered into a sub-agent, so waiting
    on `BufferedUI` must stay pending rather than waking into a spin loop."""
    parent = MagicMock()
    parent.input = parent.tools = parent
    parent.wait_for_queued_message = AsyncMock(return_value=None)
    ui = BufferedUI(parent)

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(ui.wait_for_queued_message(), timeout=0.05)

    parent.wait_for_queued_message.assert_not_called()
