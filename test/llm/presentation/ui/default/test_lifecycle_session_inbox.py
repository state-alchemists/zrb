"""The terminal chat's inbox watcher (ADR-0091): it delivers a peer's message
through the chat's own queue, labelled as another session, and the chat waits
for it to end its presence record before exiting."""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.capabilities.session_message.store import SessionMessage, post_message
from zrb.llm.contracts.shared.input_source import SESSION_INPUT
from zrb.llm.presentation.ui.default.lifecycle import (
    UILifecycle,
    create_session_inbox_watcher,
)


def _done_task():
    future = asyncio.get_running_loop().create_future()
    future.set_result(None)
    return future


def test_a_peer_message_is_submitted_as_another_session(tmp_path, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_DIR", str(tmp_path))
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_ENABLED", "on")
    post_message(
        "bold-arch-1234",
        SessionMessage("calm-beam-1234", "calm-beam-1234-x", "/w", time.time(), "hi"),
    )
    ui = MagicMock()
    ui.conversation_session_name = "bold-arch-1234-docs"
    ui.effective_message_queue.unattended_session_messages = 0

    create_session_inbox_watcher(ui).poll()

    ui.submit_message.assert_called_once()
    text, source = ui.submit_message.call_args.args
    assert text.endswith("\nhi")
    assert source == SESSION_INPUT


@pytest.mark.asyncio
async def test_exit_waits_for_the_watcher_to_end_its_presence_record():
    """Cancelling is not enough: the watcher's `finally` marks the record
    ended, and a process that exits before it runs leaves it looking live."""
    ended = []

    class FakeWatcher:
        async def run(self):
            try:
                await asyncio.sleep(3600)
            finally:
                ended.append(True)

    def start(coro):
        # The UI's own loops are mocks here; only the watcher really runs.
        if asyncio.iscoroutine(coro) and "FakeWatcher" in coro.__qualname__:
            return asyncio.ensure_future(coro)
        if asyncio.iscoroutine(coro):
            coro.close()
        return _done_task()

    async def run_app():
        # The app runs for a while, so the watcher is already polling at exit.
        await asyncio.sleep(0)

    ui = MagicMock()
    ui.snapshot_manager = None
    ui.triggers = []
    ui.trigger_tasks = []
    ui.background_tasks = set()
    ui.hook_tasks = set()
    ui.message_queue = asyncio.Queue()
    ui.drain_hook_tasks = AsyncMock()
    ui.update_system_info = AsyncMock()
    ui.application.create_background_task.side_effect = start
    ui.application.run_async = run_app
    with patch(
        "zrb.llm.presentation.ui.default.lifecycle.create_session_inbox_watcher",
        return_value=FakeWatcher(),
    ):
        await UILifecycle(ui).run_async()

    assert ended == [True]
