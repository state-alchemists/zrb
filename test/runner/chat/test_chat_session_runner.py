import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.contracts.shared.ambient_state import get_input_provenance
from zrb.llm.contracts.shared.input_source import WEB_INPUT
from zrb.llm.orchestration.task.chat.conversation_wiring import get_conversation_wiring
from zrb.runner.chat.chat_session_manager import ChatSession
from zrb.runner.chat.chat_session_runner import run_chat_session


@pytest.fixture
def mock_deps():
    session = MagicMock(spec=ChatSession)
    session.session_id = "test-id"
    session.session_name = "test-name"
    session.approval_channel = MagicMock()
    session.input_queue = asyncio.Queue()

    llm_chat_task = MagicMock()
    llm_chat_task.ui_factories = ["orig_ui"]
    llm_chat_task.approval_channels = ["orig_ch"]
    llm_chat_task.history_manager = "orig_hm"
    llm_chat_task.include_default_ui = True
    llm_chat_task.async_run = AsyncMock()

    session_manager = MagicMock()
    session_manager.history_manager = "new_hm"
    session_manager.broadcast = AsyncMock()
    session_manager.set_processing = MagicMock()

    return session, llm_chat_task, session_manager


async def _wait_for(predicate, timeout=5):
    """Poll for a runner-observable signal."""

    async def _poll():
        while not predicate():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(_poll(), timeout=timeout)


@pytest.mark.asyncio
async def test_run_chat_session_success(mock_deps):
    session, llm_chat_task, session_manager = mock_deps
    session.input_queue.put_nowait({"message": "hello", "attachments": []})

    # Run the session in a task and cancel it after it processes the message
    task = asyncio.create_task(
        run_chat_session(session, llm_chat_task, session_manager)
    )

    # Wait until the message reaches the LLM task.
    await _wait_for(lambda: llm_chat_task.async_run.called)

    llm_chat_task.async_run.assert_called_once()
    session_manager.broadcast.assert_called_with("test-id", "[USER] hello")

    # The web path must pin interactive off.
    run_session = llm_chat_task.async_run.call_args.kwargs["session"]
    assert run_session.shared_ctx.input["interactive"] == "false"

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    # The shared task's own wiring is never touched.
    assert llm_chat_task.ui_factories == ["orig_ui"]
    assert llm_chat_task.include_default_ui is True


@pytest.mark.asyncio
async def test_a_message_runs_through_its_conversations_wiring(mock_deps):
    """The run sees this conversation's wiring; the shared task is left as it was."""
    session, llm_chat_task, session_manager = mock_deps
    seen = []

    async def run(session=None):
        seen.append(get_conversation_wiring())

    llm_chat_task.async_run = AsyncMock(side_effect=run)
    session.input_queue.put_nowait({"message": "hello", "attachments": []})
    task = asyncio.create_task(
        run_chat_session(session, llm_chat_task, session_manager)
    )
    await _wait_for(lambda: seen)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    [wiring] = seen
    assert wiring.history_manager == "new_hm"
    assert wiring.approval_channels == (session.approval_channel,)
    assert wiring.hook_manager is session.hook_manager
    assert len(wiring.ui_factories) == 1
    # Bound for the run only, and nothing was swapped onto the shared task.
    assert get_conversation_wiring() is None
    assert llm_chat_task.ui_factories == ["orig_ui"]
    assert llm_chat_task.approval_channels == ["orig_ch"]
    assert llm_chat_task.history_manager == "orig_hm"


@pytest.mark.asyncio
async def test_run_chat_session_sets_web_input_provenance(mock_deps):
    session, llm_chat_task, session_manager = mock_deps
    observed = []

    async def run_with_provenance(*args, **kwargs):
        observed.append(get_input_provenance())

    llm_chat_task.async_run.side_effect = run_with_provenance
    session.input_queue.put_nowait(
        {"message": "hello", "attachments": [], "source": WEB_INPUT}
    )

    task = asyncio.create_task(
        run_chat_session(session, llm_chat_task, session_manager)
    )
    await _wait_for(lambda: observed)

    assert observed == [WEB_INPUT]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_run_chat_session_forwards_attachments_as_attach_input(mock_deps):
    """Queued attachment paths reach `ctx.input.attach`."""
    session, llm_chat_task, session_manager = mock_deps
    session.input_queue.put_nowait(
        {"message": "look at this", "attachments": ["/tmp/a.png", "/tmp/b.pdf"]}
    )

    task = asyncio.create_task(
        run_chat_session(session, llm_chat_task, session_manager)
    )
    await _wait_for(lambda: llm_chat_task.async_run.called)

    run_session = llm_chat_task.async_run.call_args.kwargs["session"]
    assert run_session.shared_ctx.input["attach"] == "/tmp/a.png,/tmp/b.pdf"

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


@pytest.mark.asyncio
async def test_run_chat_session_timeout(mock_deps):
    session, llm_chat_task, session_manager = mock_deps
    session.input_queue.put_nowait({"message": "hello", "attachments": []})

    # Make the LLM task hang
    async def hang(*args, **kwargs):
        await asyncio.sleep(1)

    llm_chat_task.async_run = hang

    with patch("zrb.runner.chat.chat_session_runner.CFG") as mock_cfg:
        mock_cfg.LLM_INPUT_QUEUE_TIMEOUT = 100
        mock_cfg.LLM_REQUEST_TIMEOUT = 1  # very short timeout for LLM request
        mock_cfg.LOGGER = MagicMock()

        task = asyncio.create_task(
            run_chat_session(session, llm_chat_task, session_manager)
        )

        # Wait for the timeout broadcast instead of sleeping past it
        def _saw_timeout():
            messages = [c.args[1] for c in session_manager.broadcast.call_args_list]
            return any("[TIMEOUT]" in m for m in messages)

        await _wait_for(_saw_timeout)

        session_manager.broadcast.assert_any_call(
            "test-id", "[TIMEOUT] LLM request timed out"
        )

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@pytest.mark.asyncio
async def test_run_chat_session_error(mock_deps):
    session, llm_chat_task, session_manager = mock_deps
    session.input_queue.put_nowait({"message": "hello", "attachments": []})

    # Make the LLM task fail once, then succeed
    llm_chat_task.async_run.side_effect = [Exception("API failure"), None]

    task = asyncio.create_task(
        run_chat_session(session, llm_chat_task, session_manager)
    )

    await _wait_for(lambda: llm_chat_task.async_run.await_count >= 1)

    # Verify error was broadcasted (exactly once — no double [ERROR] broadcast)
    error_msgs = [
        call[0][1]
        for call in session_manager.broadcast.call_args_list
        if "[ERROR]" in call[0][1]
    ]
    assert len(error_msgs) == 1
    assert "API failure" in error_msgs[0]

    # The loop survives the failure and processes the next queued message.
    session.input_queue.put_nowait({"message": "still alive?", "attachments": []})
    await _wait_for(lambda: llm_chat_task.async_run.await_count >= 2)
    assert llm_chat_task.async_run.call_count == 2

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


@pytest.mark.asyncio
async def test_run_chat_session_cancel_race_ends_as_cancellation(mock_deps):
    """A cancel() swallowed by wait_for's timeout still cancels the session."""
    session, llm_chat_task, session_manager = mock_deps

    async def timeout_eating_cancel(coro, *args, **kwargs):
        coro.close()
        # Simulate the race: cancellation is requested and delivered, but
        # swallowed — wait_for surfaces TimeoutError with cancelling() > 0.
        current = asyncio.current_task()
        assert current is not None
        current.cancel()
        try:
            await asyncio.sleep(0)
        except asyncio.CancelledError:
            pass
        raise asyncio.TimeoutError()

    with patch("asyncio.wait_for", new=timeout_eating_cancel):
        task = asyncio.create_task(
            run_chat_session(session, llm_chat_task, session_manager)
        )
        with pytest.raises(asyncio.CancelledError):
            await task

    assert task.cancelled()


@pytest.mark.asyncio
async def test_run_chat_session_input_timeout_loop(mock_deps):
    session, llm_chat_task, session_manager = mock_deps

    with patch("zrb.runner.chat.chat_session_runner.CFG") as mock_cfg:
        mock_cfg.LLM_INPUT_QUEUE_TIMEOUT = 1  # extremely short queue timeout
        mock_cfg.LLM_REQUEST_TIMEOUT = 10000
        mock_cfg.LOGGER = MagicMock()

        task = asyncio.create_task(
            run_chat_session(session, llm_chat_task, session_manager)
        )

        # Wait for the queue to timeout a few times
        await asyncio.sleep(0.05)

        # Then cancel
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        # Ensure it didn't crash during the empty timeouts
        assert llm_chat_task.async_run.call_count == 0


@pytest.mark.asyncio
async def test_cancel_mid_run_cancels_inflight_llm_task_and_leaves_the_task_untouched(
    mock_deps,
):
    """Cancellation reaps the LLM run and leaves the shared task as it was."""
    session, llm_chat_task, session_manager = mock_deps

    started = asyncio.Event()

    async def slow_run(*args, **kwargs):
        started.set()
        await asyncio.sleep(30)

    llm_chat_task.async_run = slow_run
    session.input_queue.put_nowait({"message": "hello", "attachments": []})

    task = asyncio.create_task(
        run_chat_session(session, llm_chat_task, session_manager)
    )
    await asyncio.wait_for(started.wait(), timeout=5)
    await asyncio.sleep(0.01)  # let the runner reach `await llm_task`

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert task.cancelled()
    # The shared task is untouched, cancellation or not.
    assert llm_chat_task.ui_factories == ["orig_ui"]
    assert llm_chat_task.approval_channels == ["orig_ch"]
    session_manager.set_processing.assert_any_call("test-id", False)


@pytest.mark.asyncio
async def test_cancelled_llm_run_resets_processing_and_ends_as_cancellation(mock_deps):
    """A cancelled LLM run resets processing and ends the session."""
    session, llm_chat_task, session_manager = mock_deps

    async def run_then_cancel(*args, **kwargs):
        raise asyncio.CancelledError()

    llm_chat_task.async_run = run_then_cancel
    session.input_queue.put_nowait({"message": "hello", "attachments": []})

    with pytest.raises(asyncio.CancelledError):
        await run_chat_session(session, llm_chat_task, session_manager)

    # The shared task is untouched, cancellation or not.
    assert llm_chat_task.ui_factories == ["orig_ui"]
    assert llm_chat_task.approval_channels == ["orig_ch"]
    assert llm_chat_task.history_manager == "orig_hm"
    session_manager.set_processing.assert_any_call("test-id", False)


@pytest.mark.asyncio
async def test_unexpected_setup_failure_broadcasts_and_ends_session(mock_deps):
    """Setup failures are broadcast to the client."""
    session, llm_chat_task, session_manager = mock_deps
    session_manager.set_processing = MagicMock(side_effect=RuntimeError("boom"))

    # The finally-block's own reset re-raises "boom" after broadcasting, but
    # the client-facing broadcast must have happened first.
    with pytest.raises(RuntimeError):
        await run_chat_session(session, llm_chat_task, session_manager)

    broadcasts = [call[0][1] for call in session_manager.broadcast.call_args_list]
    assert any("[ERROR]" in b and "boom" in b for b in broadcasts)


@pytest.mark.asyncio
async def test_the_ui_bound_for_a_message_is_unbound_when_it_ends(mock_deps):
    """A finished message leaves no UI behind for the route to answer through."""
    session, llm_chat_task, session_manager = mock_deps
    session.chat_ui = None
    seen_while_running = []

    async def run(session=None):
        session_obj.chat_ui = "bound-ui"
        seen_while_running.append(session_obj.chat_ui)

    session_obj = session
    llm_chat_task.async_run = AsyncMock(side_effect=run)
    session.input_queue.put_nowait({"message": "hello", "attachments": []})

    task = asyncio.create_task(
        run_chat_session(session, llm_chat_task, session_manager)
    )
    await _wait_for(lambda: llm_chat_task.async_run.called)
    await _wait_for(lambda: session.chat_ui is None)

    assert seen_while_running == ["bound-ui"]
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
