"""Tests for chat_session_manager.py."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def mock_history_manager():
    with patch("zrb.runner.chat.chat_session_manager.FileHistoryManager") as mock_fhm:
        mock_fhm.return_value.load.return_value = []
        yield


class TestChatSessionManagerCleanup:
    @pytest.fixture(autouse=True)
    def reset_singleton(self):
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        ChatSessionManager.reset_instance()
        yield
        ChatSessionManager.reset_instance()

    @pytest.mark.asyncio
    async def test_remove_session_clears_its_activity_registry_bucket(self):
        """Removing a session drops its agent_activity_registry bucket."""
        from zrb.llm.contracts.shared.agent_activity import agent_activity_registry
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = await ChatSessionManager.get_instance()
        before = agent_activity_registry.tracked_session_count()
        await manager.create_session(session_id="leak-test")
        # Still running: a finished batch drops its own bucket, so only a live
        # one is left for removal to clear.
        agent_activity_registry.start("agent-1", "researcher", session_id="leak-test")
        assert agent_activity_registry.tracked_session_count() == before + 1

        await manager.remove_session("leak-test")

        assert agent_activity_registry.tracked_session_count() == before

    @pytest.mark.asyncio
    async def test_remove_session_closes_its_feature_state(self):
        """A web session never fires SESSION_END, so removal closes feature state."""
        from zrb.contextvars import current_chat_session_id
        from zrb.llm.contracts.shared.feature_config import FeatureSessions
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        closed: list[str] = []
        sessions = FeatureSessions(lambda: "state", closed.append)
        manager = await ChatSessionManager.get_instance()
        await manager.create_session(session_id="feature-leak")
        token = current_chat_session_id.set("feature-leak")
        try:
            sessions.get()
        finally:
            current_chat_session_id.reset(token)

        await manager.remove_session("feature-leak")

        assert closed == ["state"]

    @pytest.mark.asyncio
    async def test_remove_session_clears_its_live_subagent_session_bucket(self):
        """Removing a session drops its live sub-agent session bucket."""
        from zrb.llm.orchestration.subagent.live_session import (
            live_subagent_session_registry,
        )
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = await ChatSessionManager.get_instance()
        before = live_subagent_session_registry.tracked_session_count()
        await manager.create_session(session_id="live-leak-test")
        live_subagent_session_registry.add_session(
            "live-leak-test", "agent-1", "researcher", MagicMock(), MagicMock()
        )
        assert live_subagent_session_registry.tracked_session_count() == before + 1

        await manager.remove_session("live-leak-test")

        assert live_subagent_session_registry.tracked_session_count() == before

    @pytest.mark.asyncio
    async def test_remove_session_cleans_up_its_background_shell_processes(
        self, tmp_path
    ):
        """A background shell process does not outlive session removal."""
        from zrb.llm.capabilities.tool.shell import run_shell_command
        from zrb.llm.capabilities.tool.shell.background import (
            get_shell_background_registry,
        )
        from zrb.llm.contracts.shared.ambient_state import current_chat_session_id
        from zrb.runner.chat.chat_session_manager import ChatSessionManager
        from zrb.util.contextvar_scope import scoped

        manager = await ChatSessionManager.get_instance()
        await manager.create_session(session_id="bg-leak-test")
        with scoped(current_chat_session_id, "bg-leak-test"):
            msg = await run_shell_command(
                "sleep 30", background=True, cwd=str(tmp_path)
            )
        handle = msg.split("Handle:")[1].split(".")[0].strip()

        await manager.remove_session("bg-leak-test")

        registry = get_shell_background_registry()
        result = await registry.collect(handle)
        assert "Unknown handle" in result

    @pytest.mark.asyncio
    async def test_remove_session_does_not_kill_another_sessions_process_with_the_same_name(
        self, tmp_path
    ):
        """Cleanup keys off session_id, since `session_name` is not unique."""
        from zrb.llm.capabilities.tool.shell import run_shell_command
        from zrb.llm.capabilities.tool.shell.background import (
            get_shell_background_registry,
        )
        from zrb.llm.contracts.shared.ambient_state import current_chat_session_id
        from zrb.runner.chat.chat_session_manager import ChatSessionManager
        from zrb.util.contextvar_scope import scoped

        manager = await ChatSessionManager.get_instance()
        await manager.create_session(
            session_id="dup-name-a", session_name="shared-display-name"
        )
        await manager.create_session(
            session_id="dup-name-b", session_name="shared-display-name"
        )

        with scoped(current_chat_session_id, "dup-name-a"):
            msg_a = await run_shell_command(
                "sleep 30", background=True, cwd=str(tmp_path)
            )
        with scoped(current_chat_session_id, "dup-name-b"):
            msg_b = await run_shell_command(
                "sleep 30", background=True, cwd=str(tmp_path)
            )
        handle_a = msg_a.split("Handle:")[1].split(".")[0].strip()
        handle_b = msg_b.split("Handle:")[1].split(".")[0].strip()

        await manager.remove_session("dup-name-a")

        registry = get_shell_background_registry()
        result_a = await registry.collect(handle_a)
        assert "Unknown handle" in result_a
        result_b = registry.poll(handle_b)
        assert "running" in result_b
        await registry.kill(handle_b)

    def test_get_active_tasks_empty(self):
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager.get_instance_sync()
        tasks = manager.get_active_tasks()
        assert tasks == []

    @pytest.mark.asyncio
    async def test_cancel_all_sessions(self):
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = await ChatSessionManager.get_instance()
        await manager.create_session(session_id="cancel-test")
        await manager.cancel_all_sessions()

    @pytest.mark.asyncio
    async def test_cancel_all_sessions_with_running_task(self):
        """Test canceling sessions with active task coroutines."""
        import asyncio

        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = await ChatSessionManager.get_instance()

        async def long_running():
            await asyncio.sleep(100)

        session = await manager.create_session(session_id="cancel-with-task")
        task = asyncio.create_task(long_running())
        session.task_coroutine = task

        # Add another session without task
        await manager.create_session(session_id="cancel-no-task")

        # Cancel all sessions
        await manager.cancel_all_sessions()

        assert task.cancelled() or task.done()

    def test_get_active_tasks_with_running_task(self):
        """Test get_active_tasks returns tasks that are still running."""
        import asyncio

        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager.get_instance_sync()

        # Create async task in event loop
        async def create_session_with_task():
            session = await manager.create_session(session_id="active-task-test")

            async def running():
                await asyncio.sleep(100)

            task = asyncio.create_task(running())
            session.task_coroutine = task
            return task

        # Run in async context
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            task = loop.run_until_complete(create_session_with_task())
            active_tasks = manager.get_active_tasks()
            assert len(active_tasks) == 1
            assert active_tasks[0] == task
            task.cancel()
            loop.run_until_complete(asyncio.sleep(0))
            active_tasks = manager.get_active_tasks()
            assert len(active_tasks) == 0
        finally:
            loop.close()

    @pytest.mark.asyncio
    async def test_remove_session_cancels_running_task(self):
        """An in-flight task gets cancelled before the session is dropped."""
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = await ChatSessionManager.get_instance()
        session = await manager.create_session(session_id="cancellable")

        async def _hang():
            await asyncio.sleep(60)

        session.task_coroutine = asyncio.create_task(_hang())
        await asyncio.sleep(0.01)

        removed = await manager.remove_session("cancellable")
        assert removed is True
        assert manager.get_session("cancellable") is None


class TestSessionRetention:
    """A long-running server keeps a bounded, reclaimable set of sessions."""

    @pytest.fixture(autouse=True)
    def isolate(self, tmp_path, monkeypatch):
        import tempfile

        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        ChatSessionManager.reset_instance()
        yield
        ChatSessionManager.reset_instance()

    @pytest.mark.asyncio
    async def test_remove_session_deletes_its_uploads(self):
        import os

        from zrb.runner.chat.chat_api_uploads import save_uploaded_attachment
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager()
        await manager.create_session(session_id="uploader")
        path = save_uploaded_attachment("uploader", "a.png", b"\x89PNG\r\n\x1a\n")
        assert os.path.exists(path)

        await manager.remove_session("uploader")

        assert not os.path.exists(path)
        assert not os.path.exists(os.path.dirname(path))

    @pytest.mark.asyncio
    async def test_cancel_all_sessions_reclaims_every_session_despite_a_failure(self):
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager()

        async def fails():
            raise RuntimeError("task blew up")

        async def waits():
            await asyncio.sleep(100)

        broken = await manager.create_session(session_id="broken")
        broken.task_coroutine = asyncio.create_task(fails())
        await asyncio.sleep(0)
        healthy = await manager.create_session(session_id="healthy")
        healthy.task_coroutine = asyncio.create_task(waits())
        cleared: list[str] = []

        with patch(
            "zrb.runner.chat.chat_session_manager.close_feature_sessions",
            side_effect=lambda sid: (
                cleared.append(sid),
                (
                    (_ for _ in ()).throw(RuntimeError("close failed"))
                    if sid == "broken"
                    else None
                ),
            ),
        ):
            await manager.cancel_all_sessions()

        assert healthy.task_coroutine.cancelled()
        assert sorted(cleared) == ["broken", "healthy"]
        assert manager.sessions == {}

    @pytest.mark.asyncio
    async def test_cancel_all_sessions_stops_background_shells(self):
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager()
        await manager.create_session(session_id="shell-owner")
        registry = MagicMock()
        registry.cancel_for_session = AsyncMock()

        with patch(
            "zrb.llm.capabilities.tool.shell.background.get_shell_background_registry",
            return_value=registry,
        ):
            await manager.cancel_all_sessions()

        registry.cancel_for_session.assert_awaited_once_with("shell-owner")

    @pytest.mark.asyncio
    async def test_a_session_past_the_idle_ttl_is_evicted_when_another_is_created(
        self,
    ):
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager(session_idle_ttl_seconds=10)
        stale = await manager.create_session(session_id="stale")
        stale.last_activity -= 11
        await manager.create_session(session_id="fresh")

        assert not manager.has_session("stale")
        assert manager.has_session("fresh")

    @pytest.mark.asyncio
    async def test_the_oldest_idle_session_makes_room_over_the_cap(self):
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager(max_sessions=2)
        older = await manager.create_session(session_id="older")
        newer = await manager.create_session(session_id="newer")
        older.last_activity -= 5
        newer.last_activity -= 1

        await manager.create_session(session_id="third")

        assert sorted(manager.sessions) == ["newer", "third"]

    @pytest.mark.asyncio
    async def test_a_session_in_use_is_never_evicted(self):
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager(max_sessions=1, session_idle_ttl_seconds=1)
        running = await manager.create_session(session_id="running")
        running.is_processing = True
        running.last_activity -= 100

        await manager.create_session(session_id="newcomer")
        assert manager.has_session("running")

        running.is_processing = False
        running.active_streams = 1
        await manager.create_session(session_id="another")
        assert manager.has_session("running")

        running.active_streams = 0
        running.approval_channel = MagicMock()
        running.approval_channel.has_pending_approvals.return_value = True
        await manager.create_session(session_id="yet-another")
        assert manager.has_session("running")

    @pytest.mark.asyncio
    async def test_an_evicted_session_is_cancelled_and_released(self):
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager(session_idle_ttl_seconds=1)
        stale = await manager.create_session(session_id="stale")
        stale.task_coroutine = asyncio.create_task(asyncio.sleep(100))
        stale.last_activity -= 10

        await manager.create_session(session_id="fresh")

        assert stale.task_coroutine.cancelled()

    @pytest.mark.asyncio
    async def test_an_unread_output_queue_keeps_only_the_newest_chunks(self):
        from zrb.runner.chat import chat_session as module
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager()
        session = await manager.create_session(session_id="unread")
        total = module.OUTPUT_QUEUE_MAXSIZE + 5

        for index in range(total):
            await manager.broadcast("unread", f"chunk-{index}")

        assert session.output_queue.qsize() == module.OUTPUT_QUEUE_MAXSIZE
        assert session.output_queue.get_nowait()["text"] == "chunk-5"

    @pytest.mark.asyncio
    async def test_a_full_input_queue_refuses_more_input(self):
        from zrb.runner.chat import chat_session as module
        from zrb.runner.chat.chat_session_manager import ChatSessionManager

        manager = ChatSessionManager()
        await manager.create_session(session_id="flooded")
        for _ in range(module.INPUT_QUEUE_MAXSIZE):
            await manager.send_input("flooded", "msg")

        with pytest.raises(asyncio.QueueFull):
            await manager.send_input("flooded", "one too many")
