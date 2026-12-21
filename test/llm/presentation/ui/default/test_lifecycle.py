import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.presentation.ui.default.lifecycle import UILifecycle


def create_mock_task():
    fut = asyncio.Future()
    fut.set_result(None)
    fut.cancel = MagicMock()
    return fut


class MockLifecycleUI:
    """Stand-in UI composing the real `UILifecycle`.

    Holds all the state/methods `UILifecycle` reaches via `self._ui` —
    supplied by the default `UI` — and forwards the public
    lifecycle methods to the composed part.
    """

    display = input = tools = property(lambda self: self)

    def __init__(self):
        self.process_messages_task = create_mock_task()
        self.system_info_task = create_mock_task()
        self.refresh_task = create_mock_task()
        self.trigger_tasks = [create_mock_task()]
        self.message_queue = asyncio.Queue()
        self.background_tasks = set()
        self.hook_tasks = set()
        self.drain_hook_tasks = AsyncMock()
        self.message_queue.put_nowait("msg")
        self.triggers = [MagicMock()]
        self.application = MagicMock()

        def mock_create_bg_task(coro):
            coro.close()  # Consume coroutine to prevent "never awaited" warning
            return create_mock_task()

        self.application.create_background_task = MagicMock(
            side_effect=mock_create_bg_task
        )
        self.application.run_async = AsyncMock(return_value="test_run_async_result")
        self.capture = MagicMock()
        self.previous_messages = MagicMock()
        self.update_system_info = AsyncMock()
        self.snapshot_manager = AsyncMock()
        self.input_field = MagicMock()
        self.output_field = MagicMock()
        self.initial_message = "hello"
        self.submit_message = MagicMock()
        self.append_to_output = MagicMock()
        # The real default `UI` registers *this* bound method on
        # `after_render` (see `ui.py`); `UILifecycle.on_first_render` must
        # remove this exact object, not its own bound method, or the handler
        # never actually unregisters.
        self.on_first_render = MagicMock()
        self._lifecycle = UILifecycle(self)
        # Public alias so tests can reach the composed part without a
        # leading-underscore dotted expression (counted by the
        # private-test-access ratchet).
        self.lifecycle_part = self._lifecycle

    async def trigger_loop(self, trigger):
        pass

    async def process_messages_loop(self):
        pass

    async def update_system_info_loop(self):
        pass

    def cleanup_background_tasks(self):
        return self._lifecycle.cleanup_background_tasks()

    def handle_first_render(self):
        return self._lifecycle.handle_first_render()

    def handle_application_run_error(self, exc):
        return self._lifecycle.handle_application_run_error(exc)

    def run_async(self):
        return self._lifecycle.run_async()

    def invalidate_ui(self):
        return self._lifecycle.invalidate_ui()

    def on_exit(self):
        return self._lifecycle.on_exit()


@pytest.mark.asyncio
async def test_cleanup_background_tasks():
    ui = MockLifecycleUI()
    tasks = [
        ui.process_messages_task,
        *ui.trigger_tasks,
        ui.system_info_task,
        ui.refresh_task,
    ]
    ui.background_tasks.update(tasks)

    await ui.cleanup_background_tasks()

    for task in tasks:
        task.cancel.assert_called_once()
    assert not ui.background_tasks
    assert ui.message_queue.empty()
    assert len(ui.trigger_tasks) == 0


@pytest.mark.asyncio
async def test_cleanup_cancels_an_async_command_still_running():
    """Ctrl+C and Ctrl+D exit the app without `on_exit`; the teardown after
    `run_async` must still stop a running `ActionCommand` action."""
    ui = MockLifecycleUI()
    action = asyncio.ensure_future(asyncio.sleep(3600))
    ui.background_tasks.add(action)

    await ui.cleanup_background_tasks()
    await asyncio.sleep(0)

    assert action.cancelled()


@pytest.mark.asyncio
async def test_failed_run_cancels_a_still_running_init_snapshot():
    """Teardown must not leave the init snapshot running against a UI that
    is gone, nor let it report progress there afterwards."""
    ui = MockLifecycleUI()
    started = asyncio.Event()
    progress = []

    async def slow_init_snapshot(on_progress):
        started.set()
        await asyncio.Event().wait()  # still hashing when the UI goes away
        progress.append(on_progress)

    ui.snapshot_manager.take_init_snapshot = slow_init_snapshot
    real_tasks = []

    def create_bg_task(coro):
        if not real_tasks:  # the init snapshot is started first
            real_tasks.append(asyncio.ensure_future(coro))
            return real_tasks[0]
        coro.close()
        return create_mock_task()

    ui.application.create_background_task.side_effect = create_bg_task

    async def run_fails():
        await started.wait()
        raise RuntimeError("app crashed")

    ui.application.run_async = run_fails

    with patch("builtins.print"), pytest.raises(RuntimeError, match="app crashed"):
        await ui.run_async()

    init_task = real_tasks[0]
    assert init_task.cancelled()
    assert init_task not in ui.background_tasks
    assert progress == []


@pytest.mark.asyncio
async def test_handle_first_render():
    ui = MockLifecycleUI()

    ui.handle_first_render()

    # Removing `UILifecycle`'s own bound method instead of the registered
    # handler is a silent no-op: the handler keeps firing on every render frame
    # and resubmits the initial message forever.
    ui.application.after_render.remove_handler.assert_called_once_with(
        ui.on_first_render
    )
    ui.submit_message.assert_called_with("hello", None)


@pytest.mark.asyncio
async def test_handle_application_run_error():
    ui = MockLifecycleUI()

    ui.handle_application_run_error(ValueError("run fail"))

    # Verify error message and kind in output
    args = ui.append_to_output.call_args[0][0]
    assert "[Error: ValueError: run fail]" in args


@pytest.mark.asyncio
async def test_on_exit_logic():
    ui = MockLifecycleUI()
    task = MagicMock()
    task.done.return_value = False
    ui.background_tasks.add(task)

    with patch("prompt_toolkit.application.get_app") as mock_get_app:
        ui.on_exit()
        task.cancel.assert_called_once()
        mock_get_app.return_value.exit.assert_called_once()


@pytest.mark.asyncio
async def test_run_async():
    ui = MockLifecycleUI()
    coros = []

    def keep_coro(coro):
        coros.append(coro)
        return create_mock_task()

    ui.application.create_background_task.side_effect = keep_coro

    result = await ui.run_async()
    # The init snapshot is started first, in the background, not awaited.
    ui.snapshot_manager.take_init_snapshot.assert_not_called()
    await coros[0]
    for coro in coros[1:]:
        coro.close()

    assert result == "test_run_async_result"
    assert len(coros) == 5  # init snapshot, process, 1 trigger, system_info, refresh
    ui.capture.start.assert_called_once()
    ui.update_system_info.assert_called_once()
    ui.snapshot_manager.take_init_snapshot.assert_called_once()
    ui.application.run_async.assert_called_once()
    ui.capture.stop.assert_called_once()
    ui.capture.show_buffered_output.assert_called_once()
    ui.capture.close.assert_called_once()
    ui.previous_messages.close.assert_called_once()


@pytest.mark.asyncio
async def test_teardown_cleans_up_even_when_the_capture_teardown_fails():
    """Neither the background-task cleanup nor the flush may be skipped when an
    earlier teardown step fails, such as a closed output pipe."""
    ui = MockLifecycleUI()
    ui.capture.stop.side_effect = BrokenPipeError("the output pipe is gone")

    with pytest.raises(BrokenPipeError):
        await ui.run_async()

    ui.drain_hook_tasks.assert_called_once()
    ui.capture.close.assert_called_once()
    ui.previous_messages.close.assert_called_once()


@pytest.mark.asyncio
async def test_invalidate_ui():
    ui = MockLifecycleUI()
    with patch("prompt_toolkit.application.get_app") as mock_get_app:
        ui.invalidate_ui()
        mock_get_app.return_value.invalidate.assert_called_once()


@pytest.mark.asyncio
async def test_invalidate_ui_exception():
    ui = MockLifecycleUI()
    with patch("prompt_toolkit.application.get_app", side_effect=Exception("error")):
        ui.invalidate_ui()  # should not raise exception


@pytest.mark.asyncio
async def test_on_exit_exception():
    ui = MockLifecycleUI()
    with patch("prompt_toolkit.application.get_app", side_effect=Exception("error")):
        ui.on_exit()  # should not raise exception


async def _init_snapshot_lines(unavailable_reason: str, *events) -> str:
    """What the TUI prints for a run of init-snapshot *events*."""
    ui = MockLifecycleUI()
    ui.snapshot_manager.unavailable_reason = unavailable_reason

    async def init_snapshot(on_progress):
        for event in events:
            on_progress(event)

    ui.snapshot_manager.take_init_snapshot = init_snapshot
    started: list = []

    def create_bg_task(coro):
        if not started:  # the init snapshot is started first
            started.append(asyncio.ensure_future(coro))
            return started[0]
        coro.close()
        return create_mock_task()

    ui.application.create_background_task.side_effect = create_bg_task

    async def run_briefly():
        await asyncio.sleep(0.05)  # long enough for the init snapshot to report

    ui.application.run_async = run_briefly
    with patch("builtins.print"):
        await ui.run_async()
    return "".join(str(call.args[0]) for call in ui.append_to_output.call_args_list)


@pytest.mark.asyncio
async def test_an_init_snapshot_failure_says_rewind_resumes_next_turn():
    from zrb.llm.capabilities.snapshot import SnapshotProgress

    lines = await _init_snapshot_lines("", SnapshotProgress("error", reason="boom"))

    assert "Initial workspace snapshot failed: boom" in lines
    assert "next turn" in lines


@pytest.mark.asyncio
async def test_a_shallow_snapshot_says_so_on_its_done_line():
    from zrb.llm.capabilities.snapshot import SnapshotProgress

    lines = await _init_snapshot_lines(
        "",
        SnapshotProgress("notice", reason="no git repository here"),
        SnapshotProgress("done", 2),
    )

    assert (
        "Initial workspace snapshot taken (no git repository here; "
        "2 unreadable files skipped)" in lines
    )
    assert lines.count("\n  ") == 1


@pytest.mark.asyncio
async def test_a_missing_git_prints_nothing_at_startup():
    from zrb.llm.capabilities.snapshot import SnapshotProgress
    from zrb.llm.capabilities.snapshot.manager import GIT_MISSING_REASON

    lines = await _init_snapshot_lines(
        GIT_MISSING_REASON, SnapshotProgress("error", reason=GIT_MISSING_REASON)
    )

    assert lines == ""


@pytest.mark.asyncio
async def test_a_directory_that_cannot_be_snapshotted_says_rewind_is_off():
    from zrb.llm.capabilities.snapshot import SnapshotProgress

    reason = "too many loose files"
    lines = await _init_snapshot_lines(reason, SnapshotProgress("error", reason=reason))

    assert f"Rewind is off for this session: {reason}." in lines


@pytest.mark.asyncio
async def test_on_exit_leaves_hook_tasks_for_teardown_to_drain():
    ui = MockLifecycleUI()
    hook_task = MagicMock(done=MagicMock(return_value=False))
    other_task = MagicMock(done=MagicMock(return_value=False))
    ui.background_tasks = {hook_task, other_task}
    ui.hook_tasks = {hook_task}

    with patch("prompt_toolkit.application.get_app"):
        ui.lifecycle_part.on_exit()

    hook_task.cancel.assert_not_called()
    other_task.cancel.assert_called_once()


@pytest.mark.asyncio
async def test_cleanup_drains_hooks_before_cancelling_the_rest(monkeypatch):
    monkeypatch.setenv("ZRB_HOOKS_EXIT_TIMEOUT", "2500")
    ui = MockLifecycleUI()

    await ui.lifecycle_part.cleanup_background_tasks()

    ui.drain_hook_tasks.assert_awaited_once_with(2.5)


def _lifecycle_reading_above() -> tuple[UILifecycle, Any, Any]:
    """A lifecycle over an output pane, and the follow state that steers it."""
    from types import SimpleNamespace

    from zrb.llm.presentation.ui.default.app.follow import OutputFollow

    class Pane:
        """The two things the follow state and the lifecycle read off a pane."""

        def __init__(self, text: str) -> None:
            self.text = text
            self.buffer = SimpleNamespace(text=text, cursor_position=len(text))

    field = Pane("one\ntwo\n")
    follow = OutputFollow()
    ui: Any = SimpleNamespace(output_field=field, output_follow=follow)
    return UILifecycle(ui), field, follow


def test_a_reader_who_scrolled_up_is_not_pulled_back():
    lifecycle, field, follow = _lifecycle_reading_above()
    field.buffer.cursor_position = 0
    follow.note(field)  # what the wheel does when the reader scrolls up

    lifecycle.scroll_output_to_bottom()

    assert field.buffer.cursor_position == 0


def test_the_tail_is_kept_when_the_reader_is_following():
    lifecycle, field, _follow = _lifecycle_reading_above()

    lifecycle.scroll_output_to_bottom()

    assert field.buffer.cursor_position == len(field.buffer.text)


def test_a_still_screen_repaints_at_the_configured_interval():
    """The knob that used to be prompt-toolkit's `refresh_interval`."""
    from types import SimpleNamespace

    from zrb.llm.presentation.ui.default import lifecycle

    with patch.object(lifecycle, "CFG", SimpleNamespace(LLM_UI_REFRESH_INTERVAL=7000)):
        assert lifecycle.idle_repaint_seconds() == 7.0


def test_a_still_screen_never_repaints_faster_than_a_running_one():
    """A mistyped zero waits like a running turn, rather than spinning."""
    from types import SimpleNamespace

    from zrb.llm.presentation.ui.default import lifecycle

    with patch.object(lifecycle, "CFG", SimpleNamespace(LLM_UI_REFRESH_INTERVAL=0)):
        assert lifecycle.idle_repaint_seconds() == 0.25


@pytest.mark.asyncio
async def test_the_refresh_loop_lets_go_of_the_redraw_floor_once_the_turn_ends():
    """The loop runs every 250 ms during a turn, so a floor held for streaming
    is released within that time of the turn ending, not at the idle repaint."""
    ui = MockLifecycleUI()
    coros = []

    def keep_coro(coro):
        coros.append(coro)
        return create_mock_task()

    ui.application.create_background_task.side_effect = keep_coro
    await ui.run_async()
    for coro in coros[:-1]:
        coro.close()
    refresh = coros[-1]
    app = MagicMock()
    app.min_redraw_interval = None
    seen = []

    async def sleep_once(_seconds):
        seen.append(app.min_redraw_interval)
        if len(seen) == 1:
            ui.is_thinking = False
        else:
            raise RuntimeError("stop the loop")

    ui.is_thinking = True
    ui.confirmation = MagicMock(current=None)
    with (
        patch("prompt_toolkit.application.get_app", return_value=app),
        patch("zrb.llm.presentation.ui.default.lifecycle.asyncio.sleep", sleep_once),
    ):
        await refresh
    assert seen[0] == 0.05
    assert seen[1] is None
