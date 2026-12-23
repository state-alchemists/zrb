import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.shared.input_source import KEYBOARD_INPUT
from zrb.llm.presentation.ui import idle_compaction
from zrb.llm.presentation.ui.base.message_queue import QueuedMessage
from zrb.llm.presentation.ui.base.queue_delivery import DeliveryOutcome
from zrb.llm.presentation.ui.multi import MultiUI


@pytest.fixture
def mock_child_ui():
    """Create a mock child UI for testing."""
    ui = MagicMock()
    ui.input = ui.tools = ui
    ui.display = ui
    ui.append_to_output = MagicMock()
    ui.ask_user = AsyncMock(return_value="y")
    ui.tool_call_handler = MagicMock()
    ui.tool_call_handler.check_policies = AsyncMock(return_value=None)
    ui.tool_call_handler.handle = AsyncMock(return_value=MagicMock(approved=True))
    ui.plan_mode_active = False
    ui.snapshot_manager = None
    ui.history_manager = None
    return ui


@pytest.fixture
def child_ui_1():
    ui = MagicMock()
    ui.input = ui.tools = ui
    ui.display = ui
    ui.append_to_output = MagicMock()
    ui.invalidate_ui = MagicMock()
    ui.ask_user = AsyncMock(return_value="input 1")
    ui.run_interactive_command = AsyncMock(return_value=0)
    ui.run_async = AsyncMock(return_value="done 1")
    ui.cancel_pending_confirmations = MagicMock()
    ui.tool_call_handler = MagicMock()
    ui.tool_call_handler.handle = AsyncMock(return_value="Approved 1")
    ui.plan_mode_active = False
    ui.snapshot_manager = None
    ui.history_manager = None
    return ui


@pytest.fixture
def child_ui_2():
    ui = MagicMock()
    ui.input = ui.tools = ui
    ui.display = ui
    ui.append_to_output = MagicMock()
    ui.invalidate_ui = MagicMock()
    ui.ask_user = AsyncMock(return_value="input 2")
    ui.start_event_loop = AsyncMock()
    ui.cancel_pending_confirmations = MagicMock()
    ui.plan_mode_active = False
    return ui


@pytest.fixture
def multi_ui(child_ui_1, child_ui_2):
    return MultiUI([child_ui_1, child_ui_2])


def test_a_typed_message_reaches_the_queue_with_keyboard_provenance(multi_ui):
    """`submit_message` is what a keystroke calls, and it must forward the
    source: an ordinary typed turn carries `KEYBOARD_INPUT` provenance."""
    llm_task = MagicMock()
    llm_task.display = llm_task
    multi_ui.set_llm_task(llm_task)

    with patch.object(multi_ui, "submit_user_message") as mock_submit:
        multi_ui.submit_message("typed by hand")

    mock_submit.assert_called_once_with(llm_task, "typed by hand", KEYBOARD_INPUT)


def test_submit_user_message_queues_job(mock_child_ui):
    """Test _submit_user_message queues a job."""
    multi_ui = MultiUI([mock_child_ui])
    mock_task = MagicMock()
    mock_task.display = mock_task

    multi_ui.submit_user_message(mock_task, "Hello world")

    # Verify through public behavior - message was broadcast
    mock_child_ui.append_to_output.assert_called()


@pytest.mark.asyncio
async def test_submit_user_message_broadcasts(mock_child_ui):
    """Test _submit_user_message broadcasts to all UIs."""
    multi_ui = MultiUI([mock_child_ui])
    multi_ui.append_to_output = MagicMock()

    mock_task = MagicMock()
    mock_task.display = mock_task

    multi_ui.submit_user_message(mock_task, "Hello world")

    multi_ui.append_to_output.assert_called()


def test_submit_user_message_records_once_on_the_primary_child(
    multi_ui, child_ui_1, child_ui_2
):
    """A direct `MultiUI.submit_message`/`submit_user_message` reaches no
    child's own submit boundary, so the `MultiUI` records once, on its primary
    child."""
    multi_ui.submit_message("hello")

    child_ui_1.record_submitted_message.assert_called_once_with("hello")
    child_ui_2.record_submitted_message.assert_not_called()


@pytest.mark.asyncio
async def test_multi_ui_process_messages_loop_no_busy_wait(multi_ui, monkeypatch):
    # The loop awaits each job directly rather than polling between jobs, as
    # `base/ui.py`'s twin loop does. The paste-burst merge is disabled so the
    # two rapid submits stay two jobs (this test covers queue mechanics, not
    # paste coalescing).
    monkeypatch.setattr(CFG, "LLM_UI_PASTE_MERGE_WINDOW", 0, raising=False)
    real_sleep = asyncio.sleep
    sleep_delays = []

    async def tracking_sleep(delay, *a, **kw):
        sleep_delays.append(delay)
        return await real_sleep(0, *a, **kw)

    llm_task = MagicMock()
    llm_task.display = llm_task
    llm_task.async_run = AsyncMock(return_value="AI Output")

    with patch(
        "zrb.llm.presentation.ui.multi.input.asyncio.sleep", side_effect=tracking_sleep
    ):
        multi_ui.submit_user_message(llm_task, "first")
        multi_ui.submit_user_message(llm_task, "second")

        task = asyncio.create_task(multi_ui.process_messages_loop())
        # Wait for both queued jobs to be marked done rather than sleeping a
        # fixed wall-clock delay — under load, a fixed sleep can elapse before
        # the second job finishes, making the assertion below flaky.
        await asyncio.wait_for(multi_ui.message_queue.join(), timeout=5)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    assert 0.1 not in sleep_delays
    # Both queued jobs ran: the second wasn't stuck behind a poll loop that
    # never observed the first task settle.
    assert llm_task.async_run.call_count == 2


@pytest.mark.asyncio
async def test_multi_ui_submit_message_and_stream(multi_ui):
    llm_task = MagicMock()
    llm_task.display = llm_task
    llm_task.async_run = AsyncMock(return_value="AI Output")

    multi_ui.submit_user_message(llm_task, "user query")

    # Start message processor loop manually for test
    task = asyncio.create_task(multi_ui.process_messages_loop())

    # Wait for processing (past the paste-merge settle window)
    await asyncio.wait_for(multi_ui.message_queue.join(), timeout=5)

    # _last_result_data is internal, but last_output property should reflect it
    # We'll check via mock side effect or just by calling it
    llm_task.async_run.assert_called_once()

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def test_multi_ui_submit_message_queues_even_with_a_live_run_context(multi_ui):
    """A message sent while a turn is live is queued, not delivered into it.

    Ctrl+G delivers on request (`send_queued_messages_now`); until then the
    entry stays in the queue where Up Arrow can recall it.
    """
    llm_task = MagicMock()
    llm_task.display = llm_task
    multi_ui.active_run_context = MagicMock()

    multi_ui.submit_user_message(llm_task, "edit me")

    multi_ui.active_run_context.enqueue.assert_not_called()
    assert multi_ui.message_queue.qsize() == 1


def test_multi_ui_submit_message_queues_without_a_live_run_context(multi_ui):
    """No live turn (the default) queues as well — one path, one behavior."""
    llm_task = MagicMock()
    llm_task.display = llm_task
    assert multi_ui.active_run_context is None

    multi_ui.submit_user_message(llm_task, "later")

    assert multi_ui.message_queue.qsize() == 1


def test_multi_ui_submit_message_uses_own_llm_task(multi_ui):
    """Public `submit_message` (no llm_task argument) forwards to the shared
    queue path with the queue's own task — the seam sub-agent continuation
    code uses to hand the main agent a synthesized report."""
    llm_task = MagicMock()
    llm_task.display = llm_task
    multi_ui.set_llm_task(llm_task)
    with patch.object(multi_ui, "submit_user_message") as mock_submit:
        multi_ui.submit_message("report text")
    mock_submit.assert_called_once_with(llm_task, "report text", KEYBOARD_INPUT)


@pytest.mark.asyncio
async def test_quitting_ends_the_loop_when_the_job_absorbs_its_cancel(multi_ui):
    started = asyncio.Event()

    async def absorbs_its_cancel() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return

    multi_ui.message_queue.put_nowait(
        QueuedMessage(text="hi", attachments=[], kind="message", run=absorbs_its_cancel)
    )
    loop = asyncio.create_task(multi_ui.process_messages_loop())
    await asyncio.wait_for(started.wait(), 1)

    loop.cancel()
    # `asyncio.wait`, not `wait_for`: a timeout must not cancel the loop again.
    await asyncio.wait({loop}, timeout=1)
    is_ended = loop.done()
    join = asyncio.ensure_future(multi_ui.message_queue.join())
    await asyncio.wait({join}, timeout=1)
    is_settled = join.done()
    join.cancel()
    loop.cancel()

    assert is_ended
    assert is_settled


def test_the_multi_ui_delivers_the_shared_queue_into_the_live_run(
    multi_ui, child_ui_1, child_ui_2
):
    """The children share one queue and the `MultiUI` runs the turn, so the
    delivery happens on the wrapper. No child holds a prompt: a waiting dialog
    outranks the live run, which the next test pins."""
    for child in (child_ui_1, child_ui_2):
        child.is_waiting_for_answer = False
    run_context = MagicMock()
    run_context.display = run_context
    multi_ui.active_run_context = run_context

    async def run():
        pass

    multi_ui.message_queue.put_nowait(
        QueuedMessage(text="hello", attachments=[], kind="message", run=run)
    )

    report = multi_ui.send_queued_messages_now()

    assert report.outcome is DeliveryOutcome.DELIVERED_EARLY
    assert run_context.enqueue.call_count == 1
    assert multi_ui.message_queue.qsize() == 0


def test_multi_ui_speech_does_not_flush_a_draft(multi_ui, child_ui_1, child_ui_2):
    for child in (child_ui_1, child_ui_2):
        child.is_waiting_for_answer = False
    run = MagicMock()
    run.display = run
    multi_ui.active_run_context = run

    async def run_entry():
        pass

    draft = QueuedMessage(text="draft", attachments=[], kind="message", run=run_entry)
    draft.is_being_edited = True
    multi_ui.message_queue.put_nowait(draft)

    report = multi_ui.submit_message_now("spoken", may_interrupt=False)

    assert [entry.text for entry in report.delivered_entries] == ["spoken"]
    assert multi_ui.message_queue.pending() == (draft,)
    run.enqueue.assert_called_once_with("spoken", priority="asap")


def test_the_multi_ui_waits_while_a_child_holds_a_prompt(
    multi_ui, child_ui_1, child_ui_2
):
    """A turn suspended on a child's approval keeps its run context registered,
    so the wrapper must not deliver through it."""
    child_ui_1.is_waiting_for_answer = True
    child_ui_2.is_waiting_for_answer = False
    run_context = MagicMock()
    run_context.display = run_context
    multi_ui.active_run_context = run_context

    async def run():
        pass

    multi_ui.message_queue.put_nowait(
        QueuedMessage(text="hello", attachments=[], kind="message", run=run)
    )

    report = multi_ui.send_queued_messages_now()

    assert report.outcome is DeliveryOutcome.WAITING_ON_DIALOG
    assert run_context.enqueue.call_count == 0
    assert multi_ui.message_queue.qsize() == 1


@pytest.mark.asyncio
async def test_multi_ui_loop_offers_a_quiet_chat_its_compaction(multi_ui, monkeypatch):
    """The `MultiUI` loop is the twin of `BaseUI`'s, and takes its entries the
    same way: once the chat is quiet, the idle job runs for the `MultiUI`."""
    ran_for: list = []

    async def run(ui, llm_task):
        ran_for.append(ui)

    monkeypatch.setattr(idle_compaction, "run_idle_compaction", run)
    monkeypatch.setattr(
        CFG, "LLM_IDLE_COMPACTION_DELAY_MINUTES", 0.05 / 60, raising=False
    )
    multi_ui.message_queue.last_turn_finished_at = time.monotonic()

    task = asyncio.create_task(multi_ui.process_messages_loop())
    await asyncio.wait_for(multi_ui.message_queue.join(), timeout=5)
    for _ in range(100):
        if ran_for:
            break
        await asyncio.sleep(0.02)
    task.cancel()
    await asyncio.wait({task}, timeout=1)

    assert ran_for == [multi_ui]
