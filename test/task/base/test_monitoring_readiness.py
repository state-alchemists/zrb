"""Tests for task/base/monitoring.py - BaseTaskMonitoring.monitor_task_readiness."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.context.any_context import AnyContext
from zrb.session.any_session import AnySession
from zrb.task.base.base_task import BaseTask
from zrb.task.base.execution import BaseTaskExecution
from zrb.task.base.monitoring import BaseTaskMonitoring
from zrb.task_status.task_status import TaskStatus


def _make_ctx():
    ctx = MagicMock(spec=AnyContext)
    ctx.xcom = MagicMock()
    ctx.xcom.get.return_value = None
    return ctx


def _make_task_status(is_completed=True, is_ready=True):
    status = MagicMock(spec=TaskStatus)
    status.is_completed = is_completed
    status.is_ready = is_ready
    return status


class TestMonitorTaskReadinessNoChecks:
    """Test monitor_task_readiness when there are no readiness checks."""

    @pytest.mark.asyncio
    async def test_no_readiness_checks_returns_immediately(self):
        """If readiness_checks is empty, should return immediately with a debug log."""
        task = BaseTask(name="test_task")
        monitoring = BaseTaskMonitoring(task, BaseTaskExecution(task))
        session = MagicMock(spec=AnySession)
        session.is_terminated = False

        ctx = _make_ctx()
        action_coro = MagicMock(spec=asyncio.Task)
        action_coro.done.return_value = False

        with patch.object(task, "get_ctx", return_value=ctx):
            await monitoring.monitor_task_readiness(session, action_coro)

        ctx.log_debug.assert_called_once()
        assert "No readiness checks" in ctx.log_debug.call_args[0][0]


class TestMonitorTaskReadinessSessionTerminated:
    """Test monitor_task_readiness when session terminates during sleep."""

    @pytest.mark.asyncio
    async def test_session_terminates_during_sleep(self):
        """Loop exits when session is terminated after first sleep."""
        task = BaseTask(name="test_task")
        monitoring = BaseTaskMonitoring(task, BaseTaskExecution(task))
        session = MagicMock(spec=AnySession)
        session.is_terminated = False

        ctx = _make_ctx()
        action_coro = MagicMock(spec=asyncio.Task)
        action_coro.done.return_value = False

        check_status = _make_task_status(is_completed=True, is_ready=True)
        session.get_task_status.return_value = check_status

        check_task = BaseTask(name="check_task")
        check_task.exec_chain = MagicMock(return_value=None)
        task.append_readiness_check(check_task)

        sleep_calls = []

        async def mock_sleep(duration):
            sleep_calls.append(duration)
            session.is_terminated = True

        mock_run_async = MagicMock(return_value=None)

        with patch.object(task, "get_ctx", return_value=ctx):
            with patch("asyncio.sleep", new=mock_sleep):
                with patch(
                    "zrb.task.base.monitoring.gather_fail_fast",
                    new=MagicMock(return_value=None),
                ):
                    with patch("asyncio.wait_for", new=AsyncMock(return_value=None)):
                        with (
                            patch(
                                "zrb.task.base.monitoring.run_async", new=mock_run_async
                            ),
                            patch(
                                "zrb.task.base.monitoring.run_readiness_check",
                                new=mock_run_async,
                            ),
                        ):
                            await monitoring.monitor_task_readiness(
                                session, action_coro
                            )

        assert len(sleep_calls) >= 1
        ctx.log_info.assert_called()


class TestMonitorTaskReadinessSuccess:
    """Test monitor_task_readiness with successful readiness checks."""

    @pytest.mark.asyncio
    async def test_successful_readiness_check_resets_failure_count(self):
        """When all checks complete successfully, failure_count resets to 0."""
        task = BaseTask(name="test_task")
        monitoring = BaseTaskMonitoring(task, BaseTaskExecution(task))
        check_task = BaseTask(name="check_task")
        check_task.exec_chain = MagicMock(return_value=None)
        task.append_readiness_check(check_task)

        session = MagicMock(spec=AnySession)
        session.is_terminated = False

        check_status = _make_task_status(is_completed=True, is_ready=True)
        session.get_task_status.return_value = check_status

        ctx = _make_ctx()
        action_coro = MagicMock(spec=asyncio.Task)
        action_coro.done.return_value = False

        call_count = 0

        async def mock_sleep(duration):
            nonlocal call_count
            call_count += 1
            if call_count >= 2:
                session.is_terminated = True

        mock_run_async = MagicMock(return_value=None)

        with patch.object(task, "get_ctx", return_value=ctx):
            with patch("asyncio.sleep", new=mock_sleep):
                with patch(
                    "zrb.task.base.monitoring.gather_fail_fast",
                    new=MagicMock(return_value=None),
                ):
                    with patch("asyncio.wait_for", new=AsyncMock(return_value=None)):
                        with (
                            patch(
                                "zrb.task.base.monitoring.run_async", new=mock_run_async
                            ),
                            patch(
                                "zrb.task.base.monitoring.run_readiness_check",
                                new=mock_run_async,
                            ),
                        ):
                            await monitoring.monitor_task_readiness(
                                session, action_coro
                            )

        log_calls = [str(c) for c in ctx.log_info.call_args_list]
        assert any("OK" in c for c in log_calls)


class TestMonitorTaskReadinessTimeout:
    """Test monitor_task_readiness when readiness checks time out."""

    @pytest.mark.asyncio
    async def test_timeout_increments_failure_count(self):
        """Timeout during wait_for increments failure_count and logs a warning."""
        task = BaseTask(name="test_task")
        monitoring = BaseTaskMonitoring(task, BaseTaskExecution(task))
        check_task = BaseTask(name="check_task")
        check_task.exec_chain = MagicMock(return_value=None)
        task.append_readiness_check(check_task)
        # High threshold: only test timeout behavior, not threshold restart
        task.readiness_failure_threshold = 99

        session = MagicMock(spec=AnySession)
        session.is_terminated = False

        check_status = _make_task_status(is_completed=False, is_ready=False)
        session.get_task_status.return_value = check_status

        ctx = _make_ctx()
        action_coro = MagicMock(spec=asyncio.Task)
        action_coro.done.return_value = False

        call_count = 0

        async def mock_sleep(duration):
            nonlocal call_count
            call_count += 1
            if call_count >= 2:
                session.is_terminated = True

        mock_run_async = MagicMock(return_value=None)

        with patch.object(task, "get_ctx", return_value=ctx):
            with patch("asyncio.sleep", new=mock_sleep):
                with patch(
                    "zrb.task.base.monitoring.gather_fail_fast",
                    side_effect=asyncio.TimeoutError,
                ):
                    with (
                        patch("zrb.task.base.monitoring.run_async", new=mock_run_async),
                        patch(
                            "zrb.task.base.monitoring.run_readiness_check",
                            new=mock_run_async,
                        ),
                    ):
                        await monitoring.monitor_task_readiness(session, action_coro)

        assert ctx.log_warning.called
        warning_calls = [str(c) for c in ctx.log_warning.call_args_list]
        assert any("timed out" in c for c in warning_calls)


class TestMonitorTaskReadinessFailureThreshold:
    """Test that threshold reached causes task cancellation and re-execution."""

    @pytest.mark.asyncio
    async def test_threshold_reached_cancels_and_restarts(self):
        """When failure threshold is reached, cancel action and re-execute."""
        task = BaseTask(name="test_task")
        monitoring = BaseTaskMonitoring(task, BaseTaskExecution(task))
        check_task = BaseTask(name="check_task")
        check_task.exec_chain = MagicMock(return_value=None)
        task.append_readiness_check(check_task)
        task.readiness_failure_threshold = 1

        session = MagicMock(spec=AnySession)
        session.is_terminated = False

        check_status = _make_task_status(is_completed=False, is_ready=False)
        task_status = _make_task_status()
        session.get_task_status.side_effect = lambda t: (
            check_status if t is check_task else task_status
        )

        ctx = _make_ctx()
        action_coro = MagicMock(spec=asyncio.Task)
        action_coro.done.return_value = False

        call_count = 0

        async def mock_sleep(duration):
            nonlocal call_count
            call_count += 1
            if call_count >= 2:
                session.is_terminated = True

        mock_run_async = MagicMock(return_value=None)
        mock_exec = MagicMock(return_value=None)
        mock_restart = AsyncMock(return_value=None)

        with patch.object(task, "get_ctx", return_value=ctx):
            with patch("asyncio.sleep", new=mock_sleep):
                with patch(
                    "zrb.task.base.monitoring.gather_fail_fast",
                    side_effect=asyncio.TimeoutError,
                ):
                    with (
                        patch("zrb.task.base.monitoring.run_async", new=mock_run_async),
                        patch(
                            "zrb.task.base.monitoring.run_readiness_check",
                            new=mock_run_async,
                        ),
                    ):
                        # The restart re-runs the action; here only that it was
                        # scheduled matters, so the re-run is stubbed out.
                        with patch.object(
                            BaseTaskMonitoring, "_restart_action", new=mock_restart
                        ):
                            with patch.object(
                                BaseTaskExecution,
                                "execute_action_with_retry",
                                new=mock_exec,
                            ):
                                try:
                                    await monitoring.monitor_task_readiness(
                                        session, action_coro
                                    )
                                except Exception:
                                    pass

        assert ctx.log_warning.called
        # Let the scheduled restart run: its coroutine must be awaited, not leaked.
        await asyncio.sleep(0)
        mock_restart.assert_awaited()


class TestMonitorTaskReadinessCancelled:
    """Test monitor_task_readiness when CancelledError is raised."""

    @pytest.mark.asyncio
    async def test_cancelled_error_breaks_loop(self):
        """CancelledError during check breaks the monitoring loop cleanly."""
        task = BaseTask(name="test_task")
        monitoring = BaseTaskMonitoring(task, BaseTaskExecution(task))
        check_task = BaseTask(name="check_task")
        check_task.exec_chain = MagicMock(return_value=None)
        task.append_readiness_check(check_task)

        session = MagicMock(spec=AnySession)
        session.is_terminated = False

        check_status = _make_task_status(is_completed=False, is_ready=False)
        session.get_task_status.return_value = check_status

        ctx = _make_ctx()
        action_coro = MagicMock(spec=asyncio.Task)
        action_coro.done.return_value = False

        async def mock_sleep(duration):
            pass

        with patch.object(task, "get_ctx", return_value=ctx):
            with patch("asyncio.sleep", new=mock_sleep):
                with (
                    patch(
                        "zrb.task.base.monitoring.run_async",
                        new=MagicMock(return_value=None),
                    ),
                    patch(
                        "zrb.task.base.monitoring.run_readiness_check",
                        new=MagicMock(return_value=None),
                    ),
                ):
                    with patch(
                        "zrb.task.base.monitoring.gather_fail_fast",
                        side_effect=asyncio.CancelledError,
                    ):
                        await monitoring.monitor_task_readiness(session, action_coro)

        info_calls = [str(c) for c in ctx.log_info.call_args_list]
        assert any(
            "cancel" in c.lower() or "interrupt" in c.lower() for c in info_calls
        )


class TestMonitorTaskReadinessFiniteAction:
    """A monitor must not outlive the action it watches."""

    @pytest.mark.asyncio
    async def test_finite_action_with_monitoring_finishes(self):
        """A completed action ends its monitor so the deferred wait terminates."""
        task = BaseTask(
            name="main",
            action="done",
            readiness_check=BaseTask(name="check", action="ok"),
            readiness_check_delay=0,
            readiness_check_period=0.01,
            monitor_readiness=True,
        )

        result = await asyncio.wait_for(task.async_run(), timeout=5)

        assert result == "done"


class TestMonitorTaskReadinessRestartKeepsDownstreamRunnable:
    """A restart must leave the task runnable for the tasks gated on it."""

    @pytest.mark.asyncio
    async def test_downstream_runs_after_a_readiness_restart(self):
        """The restarted task stays ready, so its downstream is not stranded.

        The downstream is reachable from a second, slower upstream, and that
        is the only path left once the restart has happened: the run must
        still visit it there rather than finish with the downstream skipped.
        """
        action_calls = 0
        check_calls = 0
        downstream_runs: list[str] = []

        async def action(_ctx):
            nonlocal action_calls
            action_calls += 1
            if action_calls == 1:
                # Holds until the monitor restarts the task.
                await asyncio.Event().wait()
            return "restarted"

        async def flaky_check(_ctx):
            nonlocal check_calls
            check_calls += 1
            if check_calls > 1:
                raise RuntimeError("service went away")

        async def slow_action(_ctx):
            # Outlives the restart, so the downstream is visited afterwards.
            await asyncio.sleep(0.3)
            return "slow"

        async def downstream_action(_ctx):
            downstream_runs.append("downstream")
            return "downstream"

        restarted = BaseTask(
            name="restarted",
            action=action,
            readiness_check=BaseTask(name="flaky-check", action=flaky_check),
            readiness_check_delay=0,
            readiness_check_period=0.01,
            readiness_failure_threshold=1,
            monitor_readiness=True,
        )
        slow_upstream = BaseTask(name="slow-upstream", action=slow_action)
        downstream = BaseTask(name="downstream", action=downstream_action)
        downstream << [restarted, slow_upstream]

        result = await asyncio.wait_for(downstream.async_run(), timeout=10)

        assert action_calls == 2, "the monitor restarts the action exactly once"
        assert downstream_runs == ["downstream"]
        assert result == "downstream"


class TestMonitorTaskReadinessThresholdNormalization:
    """A non-positive threshold must not restart a healthy action forever."""

    @pytest.mark.asyncio
    async def test_zero_failure_threshold_does_not_restart_a_healthy_action(self):
        """Explicit 0 is a supported value; it must behave like 1, not like 0."""
        check_task = BaseTask(name="check_task")
        task = BaseTask(
            name="test_task",
            readiness_check=check_task,
            readiness_check_period=0.01,
            readiness_failure_threshold=0,
        )
        monitoring = BaseTaskMonitoring(task, BaseTaskExecution(task))

        session = MagicMock(spec=AnySession)
        session.is_terminated = False
        check_status = _make_task_status(is_completed=True, is_ready=True)
        task_status = _make_task_status()
        session.get_task_status.side_effect = lambda t: (
            check_status if t is check_task else task_status
        )

        ctx = _make_ctx()
        action_coro = asyncio.create_task(asyncio.Event().wait())
        restart = AsyncMock(return_value=None)

        async def stop_monitoring():
            await asyncio.sleep(0.1)
            session.is_terminated = True

        stopper = asyncio.create_task(stop_monitoring())
        try:
            with patch.object(task, "get_ctx", return_value=ctx):
                with patch(
                    "zrb.task.base.monitoring.run_readiness_check",
                    new=AsyncMock(return_value=None),
                ):
                    with patch.object(
                        BaseTaskExecution,
                        "execute_action_with_retry",
                        new=restart,
                    ):
                        await asyncio.wait_for(
                            monitoring.monitor_task_readiness(session, action_coro),
                            timeout=5,
                        )
            assert not action_coro.done(), "a healthy action must keep running"
            restart.assert_not_called()
        finally:
            action_coro.cancel()
            stopper.cancel()
            await asyncio.gather(action_coro, stopper, return_exceptions=True)
