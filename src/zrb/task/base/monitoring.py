"""`BaseTask`'s post-ready readiness monitoring (`self._base_monitoring`)."""

import asyncio
from typing import TYPE_CHECKING

from zrb.context.any_context import AnyContext
from zrb.session.any_session import AnySession
from zrb.task.any_task import AnyTask
from zrb.task.base.execution import run_readiness_check
from zrb.util.run import gather_fail_fast, gather_isolated, run_async
from zrb.xcom.xcom import Xcom

if TYPE_CHECKING:
    from zrb.task.base.base_task import BaseTask
    from zrb.task.base.execution import BaseTaskExecution


class BaseTaskMonitoring:
    """Re-checks readiness after a task is ready and re-runs its action on failure."""

    def __init__(self, task: "BaseTask", base_execution: "BaseTaskExecution") -> None:
        self._task = task
        self._base_execution = base_execution

    async def monitor_task_readiness(
        self, session: AnySession, action_coro: asyncio.Task
    ):
        """Re-check readiness periodically; restart the action past the threshold.

        Stops once the monitored action is done: `Session.wait_deferred` waits
        for every monitor before it terminates the session, so a monitor that
        outlived a finite action would hang the run.
        """
        task = self._task
        ctx = task.get_ctx(session)
        readiness_checks, check_period, fail_threshold, timeout = (
            self.get_readiness_config()
        )

        if not readiness_checks:
            ctx.log_debug("No readiness checks defined, monitoring is not applicable.")
            return

        failure_count = 0
        ctx.log_info("Starting readiness monitoring...")

        while _is_monitoring(session, action_coro):
            await asyncio.sleep(check_period)
            if not _is_monitoring(session, action_coro):
                break

            if failure_count < fail_threshold:
                failure_count = await self._check_readiness_once(
                    session, readiness_checks, timeout, failure_count, fail_threshold
                )
                if failure_count is None:
                    break

            if failure_count >= fail_threshold:
                ctx.log_warning(
                    f"Readiness failure threshold ({fail_threshold}) reached."
                )
                action_coro = await self._handle_threshold_reached(
                    session, action_coro, ctx
                )
                failure_count = 0
                ctx.log_info("Continuing monitoring...")

        ctx.log_info("Stopping readiness monitoring.")

    def get_readiness_config(self) -> tuple[list[AnyTask], float, int, float]:
        """Return (checks, period, failure threshold, timeout).

        The failure threshold is at least 1: with a non-positive value the
        loop would skip every check (`failure_count < threshold` is false) and
        then restart the action each period (`failure_count >= threshold`).
        """
        task = self._task
        checks = task.readiness_checks
        return (
            checks,
            task.readiness_check_period,
            max(1, task.readiness_failure_threshold),
            task.readiness_timeout,
        )

    async def _check_readiness_once(
        self,
        session: AnySession,
        readiness_checks: list[AnyTask],
        timeout: float,
        failure_count: int,
        fail_threshold: int,
    ) -> int | None:
        """Run one periodic check; return the new failure count.

        Returns None when monitoring was cancelled or interrupted.
        """
        ctx = self._task.get_ctx(session)
        ctx.log_info("Performing periodic readiness check...")
        self._reset_readiness_checks(session, readiness_checks, ctx)
        try:
            if await self._has_passed_readiness_checks(
                session, readiness_checks, timeout
            ):
                ctx.log_info("Readiness check OK.")
                return 0
            ctx.log_warning("Periodic readiness check failed (tasks did not complete).")
            return failure_count + 1
        except asyncio.TimeoutError:
            ctx.log_warning(
                f"Readiness check timed out ({timeout}s). "
                f"Failure count: {failure_count + 1}/{fail_threshold}"
            )
            return failure_count + 1
        except (asyncio.CancelledError, KeyboardInterrupt):
            ctx.log_info("Monitoring cancelled or interrupted.")
            return None
        except Exception as e:
            ctx.log_error(
                f"Readiness check failed with exception: {e}. "
                f"Failure count: {failure_count + 1}"
            )
            return failure_count + 1

    def _reset_readiness_checks(
        self, session: AnySession, readiness_checks: list[AnyTask], ctx: AnyContext
    ) -> None:
        """Reset status and XCom data for readiness check tasks."""
        for check in readiness_checks:
            session.get_task_status(check).reset_history()
            session.get_task_status(check).reset()
            check_xcom: Xcom | None = ctx.xcom.get(check.name)
            if check_xcom is not None:
                check_xcom.clear()

    async def _has_passed_readiness_checks(
        self,
        session: AnySession,
        readiness_checks: list[AnyTask],
        readiness_timeout: float,
    ) -> bool:
        """Run all readiness checks and return True if all completed successfully."""
        readiness_check_coros = [
            run_readiness_check(session, check) for check in readiness_checks
        ]
        try:
            gather_coro = gather_fail_fast(*readiness_check_coros)
            if readiness_timeout > 0:
                await asyncio.wait_for(gather_coro, timeout=readiness_timeout)
            else:
                await gather_coro
            return all(
                session.get_task_status(check).is_completed
                for check in readiness_checks
            )
        except Exception:
            for check in readiness_checks:
                if not session.get_task_status(check).is_ready:
                    session.get_task_status(check).mark_as_failed()
            raise

    async def _handle_threshold_reached(
        self,
        session: AnySession,
        action_coro: asyncio.Task,
        ctx: AnyContext,
    ) -> asyncio.Task:
        """Cancel the action, reset the task, and return the re-started action."""
        task = self._task
        if action_coro.done():
            # Finished while the readiness check ran: restarting it would run a
            # completed action again.
            ctx.log_info("Action already finished; not restarting it.")
            return action_coro
        ctx.log_info("Cancelling original task action...")
        action_coro.cancel()
        try:
            await action_coro
        except asyncio.CancelledError:
            # Re-raise only if the monitor itself is being cancelled.
            current = asyncio.current_task()
            if current is not None and current.cancelling() > 0:
                raise
        except Exception as e:
            # Already handled by the retry loop.
            ctx.log_debug(f"Cancelled action's own error handling: {e}")

        ctx.log_info("Resetting task status.")
        session.get_task_status(task).reset()

        ctx.log_info("Re-executing task action...")
        new_action_coro = asyncio.create_task(self._restart_action(session, ctx))
        session.defer_action(task, new_action_coro)
        return new_action_coro

    async def _restart_action(self, session: AnySession, ctx: AnyContext):
        """Re-run the action, then restore the readiness `reset()` cleared.

        The retry loop marks a task completed but never ready, so a restarted
        task would stay not-ready for the rest of the run and every task gated
        on it would be refused without a word.
        """
        task = self._task
        result = await run_async(
            self._base_execution.execute_action_with_retry(session)
        )
        task_status = session.get_task_status(task)
        if task_status.is_completed:
            ctx.log_info("Marked as ready")
            task_status.mark_as_ready()
            await self._revisit_downstream(session)
        return result

    async def _revisit_downstream(self, session: AnySession) -> None:
        """Visit the downstream tasks again after a restart.

        `reset()` cleared ready while the action ran, so a sibling upstream that
        finished in that window found this task unready and left; nothing else
        visits the downstream once this chain ends.
        """
        if session.is_terminated:
            return
        nexts = session.get_next_tasks(self._task)
        if nexts:
            await gather_isolated(
                *(run_async(next_task.exec_chain(session)) for next_task in nexts)
            )


def _is_monitoring(session: AnySession, action_coro: asyncio.Task) -> bool:
    return not session.is_terminated and not action_coro.done()
