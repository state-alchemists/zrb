"""`BaseTask`'s run/retry/readiness state machine (`self._base_execution`).

`BaseTaskMonitoring` references this part, so it is wired back afterwards via
`set_monitoring`.
"""

import asyncio
import traceback
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from zrb.context.any_context import AnyContext, current_ctx
from zrb.session.any_session import AnySession
from zrb.util.attr import get_bool_attr
from zrb.util.exception import exception_summary
from zrb.util.run import gather_fail_fast, gather_isolated, has_failed, run_async
from zrb.xcom.xcom import Xcom

if TYPE_CHECKING:
    from zrb.task.any_task import AnyTask
    from zrb.task.base.base_task import BaseTask
    from zrb.task.base.monitoring import BaseTaskMonitoring

_SHARED_CHECK_POLL_INTERVAL = 0.05


class BaseTaskExecution:
    """Runs a `BaseTask`'s action, retries, readiness checks, and fallbacks."""

    def __init__(self, task: "BaseTask") -> None:
        self._task = task
        self._base_monitoring: "BaseTaskMonitoring | None" = None

    def set_monitoring(self, base_monitoring: "BaseTaskMonitoring") -> None:
        """Wire the sibling `BaseTaskMonitoring`, constructed after this part."""
        self._base_monitoring = base_monitoring

    async def execute_task_chain(self, session: AnySession):
        """Execute the task, then its next tasks."""
        task = self._task
        if session.is_terminated:
            return
        result = None
        if session.is_allowed_to_run(task):
            result = await self.execute_task_action(session)
        elif not session.get_task_status(task).is_skipped:
            return
        # A skipped task is not run, but it counts as satisfied: a downstream
        # reachable only through it still has to be visited, or the graph it
        # belongs to never finishes.
        nexts = session.get_next_tasks(task)
        if session.is_terminated or len(nexts) == 0:
            return result
        next_coros = [run_async(next_task.exec_chain(session)) for next_task in nexts]
        await gather_isolated(*next_coros)
        return result

    async def execute_task_action(self, session: AnySession):
        """Execute the task's action, honoring run permission and condition."""
        task = self._task
        ctx = task.get_ctx(session)
        token = current_ctx.set(ctx)
        try:
            if not session.is_allowed_to_run(task):
                ctx.log_info("Not allowed to run")
                return
            if not self.should_execute_task(session):
                ctx.log_info("Marked as skipped (condition false)")
                session.get_task_status(task).mark_as_skipped()
                # Explicit successors are skipped, never run, exactly as the
                # permanent-failure path treats them: a skipped task lets its
                # downstreams run, so their own downstreams resolve instead of
                # waiting forever on a successor nobody started.
                self.skip_successors(session)
                return
            return await run_async(self.execute_action_until_ready(session))
        finally:
            current_ctx.reset(token)

    def should_execute_task(self, session: AnySession) -> bool:
        """Evaluate the task's execute_condition."""
        task = self._task
        return get_bool_attr(task.get_ctx(session), task.execute_condition, True)

    async def execute_action_until_ready(self, session: AnySession):
        """Run the action, concurrently with readiness checks when any exist."""
        task = self._task
        if not task.readiness_checks:
            return await self._execute_action_without_readiness_checks(session)
        return await self._execute_action_with_readiness_checks(session)

    async def execute_action_with_retry(self, session: AnySession) -> Any:
        """Run the action with retries, then successors or fallbacks."""
        task = self._task
        ctx = task.get_ctx(session)
        max_attempt = task.retries + 1
        ctx.set_max_attempt(max_attempt)

        for attempt in range(max_attempt):
            ctx.set_attempt(attempt + 1)
            if attempt > 0:
                ctx.log_info(f"Retrying in {task.retry_period}s...")
                await asyncio.sleep(task.retry_period)
            try:
                result = await self._run_action_attempt(session, ctx)
            except (
                asyncio.CancelledError,
                KeyboardInterrupt,
                GeneratorExit,
                SystemExit,
            ):
                # SystemExit is a request to stop the process, not a failure.
                ctx.log_warning("Task cancelled or interrupted")
                session.get_task_status(task).mark_as_failed()
                raise
            except BaseException as e:
                ctx.log_error(
                    f"Attempt {attempt + 1}/{max_attempt} failed: "
                    f"{exception_summary(e)}"
                )
                session.get_task_status(task).mark_as_failed()
                if self._should_retry(ctx, attempt, max_attempt, e):
                    continue
                self._mark_permanently_failed(session, ctx)
                await run_async(self.execute_fallbacks(session))
                raise e
            else:
                # Outside the try: a failing successor must not retry this action.
                await run_async(self.execute_successors(session))
                return result

    async def run_default_action(self, ctx: AnyContext) -> Any:
        """Run `task.action`: the default `BaseTask.exec_action` body."""
        action = self._task.action
        if action is None:
            ctx.log_debug("No action defined for this task.")
            return None
        if isinstance(action, str):
            ctx.log_debug(f"Literal action string: {action}")
            return action
        if callable(action):
            # A `Tpl` (or any other callable object) has no `__name__`.
            action_name = getattr(action, "__name__", repr(action))
            ctx.log_debug(f"Executing callable action: {action_name}")
            return await run_async(action(ctx))
        ctx.log_warning(f"Unsupported action type: {type(action)}")
        return None

    async def execute_successors(self, session: "AnySession"):
        """Executes all successor tasks."""
        await self._execute_task_group(session, self._task.successors, "successor")

    def skip_successors(self, session: AnySession):
        """Marks all successor tasks as skipped."""
        self._skip_task_group(session, self._task.successors, "successor")

    async def execute_fallbacks(self, session: AnySession):
        """Executes all fallback tasks."""
        await self._execute_task_group(session, self._task.fallbacks, "fallback")

    def skip_fallbacks(self, session: AnySession):
        """Record that this task needs none of its fallback tasks to run.

        The write-off belongs to this task's edge to each fallback, not to the
        fallback: a task another parent also names as its fallback is still
        needed there, and marking the shared fallback skipped is what writes the
        rollback off before that parent can fail. The fallback's own status is
        left alone, so an outcome it already reached still reads true.
        """
        fallbacks = self._task.fallbacks
        if not fallbacks:
            return
        ctx = self._task.get_ctx(session)
        ctx.log_info(f"Skipping {len(fallbacks)} fallback(s)")
        for fallback in fallbacks:
            session.mark_as_unneeded_from(fallback, self._task)

    async def _execute_action_without_readiness_checks(self, session: AnySession):
        """No readiness checks configured: run the action and wait for it directly."""
        task = self._task
        ctx = task.get_ctx(session)
        ctx.log_info("No readiness checks")
        result = await run_async(self.execute_action_with_retry(session))
        if session.get_task_status(task).is_completed:
            ctx.log_info("Marked as ready")
            session.get_task_status(task).mark_as_ready()
        return result

    async def _execute_action_with_readiness_checks(self, session: AnySession):
        """Run the action alongside its readiness checks and defer it."""
        task = self._task
        ctx = task.get_ctx(session)
        readiness_check_delay = task.readiness_check_delay
        monitor_readiness = bool(task.monitor_readiness)

        ctx.log_info("Starting action and readiness checks")
        # Mark started before the first suspension point: `is_allowed_to_run`
        # gates on `is_started`, so two upstreams completing in the same tick
        # would otherwise both pass the gate and run the action twice. The retry
        # loop's own per-attempt mark_as_started makes this idempotent.
        session.get_task_status(task).mark_as_started()
        action_coro = asyncio.create_task(
            run_async(self.execute_action_with_retry(session))
        )

        try:
            await asyncio.sleep(readiness_check_delay)

            ctx.log_info("Waiting for readiness checks")
            readiness_passed, readiness_error = await self._await_readiness(
                session, action_coro, task.readiness_timeout
            )

            if not readiness_passed:
                await self._handle_readiness_failure(
                    session, action_coro, readiness_error
                )

            session.defer_action(task, action_coro)

            if readiness_passed and monitor_readiness:
                self._defer_readiness_monitoring(session, action_coro)

            # The action's result is delivered through the deferred action_coro.
            return None
        except (asyncio.CancelledError, KeyboardInterrupt, GeneratorExit):
            action_coro.cancel()
            raise

    def _defer_readiness_monitoring(
        self, session: AnySession, action_coro: "asyncio.Task"
    ) -> None:
        if self._base_monitoring is None:
            raise RuntimeError(
                "readiness monitoring was requested, but this task has no "
                "monitoring helper to run it"
            )
        monitor_coro = asyncio.create_task(
            run_async(
                self._base_monitoring.monitor_task_readiness(session, action_coro)
            )
        )
        session.defer_monitoring(self._task, monitor_coro)

    async def _await_readiness(
        self,
        session: AnySession,
        action_coro: "asyncio.Task",
        readiness_timeout: float,
    ) -> tuple[bool, BaseException | None]:
        """Wait for the readiness checks under the aggregate cap.

        Returns whether they passed and the error that stopped them. A check
        that raises is reported rather than propagated: `_handle_readiness_failure`
        decides what the run does about it, and it needs the original error.
        """
        task = self._task
        ctx = task.get_ctx(session)
        try:
            # Aggregate cap (defaults to CFG.TASK_READINESS_TIMEOUT); the same
            # knob bounds each monitoring round. Non-positive disables it.
            async with asyncio.timeout(
                readiness_timeout if readiness_timeout > 0 else None
            ):
                is_action_failed = await _has_action_failed_by_readiness(
                    [
                        run_readiness_check(session, check)
                        for check in task.readiness_checks
                    ],
                    action_coro,
                )
            return self._is_readiness_confirmed(session, is_action_failed), None
        except asyncio.TimeoutError as e:
            self._log_readiness_timeout(ctx, e, readiness_timeout)
            return False, e
        except Exception as e:
            ctx.log_error(f"Readiness check failed with exception: {e}")
            return False, e

    def _is_readiness_confirmed(
        self, session: AnySession, is_action_failed: bool
    ) -> bool:
        task = self._task
        ctx = task.get_ctx(session)
        if is_action_failed:
            ctx.log_error("Action failed before readiness checks passed")
            return False
        if not all(
            session.get_task_status(check).is_completed
            for check in task.readiness_checks
        ):
            ctx.log_warning(
                "One or more readiness checks did not complete successfully."
            )
            return False
        ctx.log_info("Readiness checks completed successfully")
        # Gate on permanent failure only: `is_failed` is transient between
        # retry attempts, and readiness is never re-evaluated, so gating on
        # it could skip mark_as_ready forever.
        if not session.get_task_status(task).is_permanently_failed:
            ctx.log_info("Marked as ready")
            session.get_task_status(task).mark_as_ready()
        return True

    def _log_readiness_timeout(
        self, ctx: AnyContext, error: asyncio.TimeoutError, readiness_timeout: float
    ) -> None:
        # A check can raise TimeoutError itself; only blame the cap when one
        # is set.
        if readiness_timeout > 0:
            ctx.log_error(
                f"Readiness checks exceeded the {readiness_timeout}s aggregate "
                "timeout (readiness_timeout / TASK_READINESS_TIMEOUT); "
                "failing task"
            )
        else:
            ctx.log_error(f"Readiness check timed out: {error}")

    async def _handle_readiness_failure(
        self,
        session: AnySession,
        action_coro: "asyncio.Task",
        readiness_error: BaseException | None,
    ) -> None:
        """Cancel the action, fail the task, run fallbacks, and raise.

        Raises the action's own error first, then the readiness error, then a
        generic one.
        """
        task = self._task
        ctx = task.get_ctx(session)
        # Deferring a possibly never-ending action would hang wait_deferred.
        ctx.log_error("Readiness failed; cancelling action and failing task")
        action_coro.cancel()
        action_error: BaseException | None = None
        try:
            await action_coro
        except asyncio.CancelledError:
            pass
        except BaseException as e:
            action_error = e
        task_status = session.get_task_status(task)
        if not task_status.is_permanently_failed and not task_status.is_completed:
            # Skip if the action already reached a terminal state (its
            # fallbacks or successors already ran).
            task_status.mark_as_permanently_failed()
            self.skip_successors(session)
            await run_async(self.execute_fallbacks(session))
        if action_error is not None:
            raise action_error
        if readiness_error is not None:
            raise readiness_error
        raise RuntimeError(f"Readiness checks for task '{task.name}' did not complete")

    async def _run_action_attempt(self, session: AnySession, ctx: AnyContext) -> object:
        task = self._task
        ctx.log_info("Marked as started")
        session.get_task_status(task).mark_as_started()

        result = await run_async(task.exec_action(ctx))

        ctx.log_info("Marked as completed")
        session.get_task_status(task).mark_as_completed()

        task_xcom: Xcom | None = ctx.xcom.get(task.name)
        if task_xcom is not None:
            task_xcom.push(result)

        self.skip_fallbacks(session)
        return result

    def _should_retry(
        self, ctx: AnyContext, attempt: int, max_attempt: int, error: BaseException
    ) -> bool:
        if attempt >= max_attempt - 1:
            return False
        retry_if = self._task.retry_if
        if retry_if is not None and not self._is_retryable(ctx, retry_if, error):
            ctx.log_error("Not retryable, skipping remaining attempts")
            return False
        return True

    def _is_retryable(
        self,
        ctx: AnyContext,
        retry_if: Callable[[BaseException], bool],
        error: BaseException,
    ) -> bool:
        """Evaluate `retry_if`; a predicate that raises means "not retryable".

        Called inside the failure handler, so a predicate error would otherwise
        replace the action's error and skip the permanent-failure path.
        """
        try:
            return bool(retry_if(error))
        except Exception as predicate_error:
            ctx.log_error(
                f"retry_if raised {exception_summary(predicate_error)}; "
                "treating as not retryable"
            )
            return False

    def _mark_permanently_failed(self, session: AnySession, ctx: AnyContext) -> None:
        ctx.log_error("Marked as permanently failed")
        ctx.log_debug(traceback.format_exc())
        session.get_task_status(self._task).mark_as_permanently_failed()
        self.skip_successors(session)

    async def _execute_task_group(
        self,
        session: "AnySession",
        task_list: list,
        group_name: str,
    ) -> None:
        """Execute the tasks of a successor or fallback group this task needs."""
        ctx = self._task.get_ctx(session)
        # A group task this task wrote off is not run for it. The write-off
        # belongs to the edge, so the same task still runs for a parent that
        # needs it -- a rollback shared by two tasks survives the healthy one.
        needed_tasks = [t for t in task_list if session.is_needed_from(t, self._task)]
        if needed_tasks:
            ctx.log_info(f"Executing {len(needed_tasks)} {group_name}(s)")
            coros = [run_async(t.exec_chain(session)) for t in needed_tasks]
            await gather_isolated(*coros)
        else:
            ctx.log_debug(f"No {group_name}s to execute.")

    def _skip_task_group(
        self,
        session: "AnySession",
        task_list: list,
        group_name: str,
    ) -> None:
        """Mark tasks as skipped."""
        ctx = self._task.get_ctx(session)
        if task_list:
            ctx.log_info(f"Skipping {len(task_list)} {group_name}(s)")
            for t in task_list:
                status = session.get_task_status(t)
                # A task that already started owns its own outcome: marking it
                # skipped would let its downstreams run while its action is
                # still in flight, and mislabel one that already finished.
                if status.is_started or status.is_completed or status.is_skipped:
                    continue
                status.mark_as_skipped()


async def run_readiness_check(session: AnySession, check: "AnyTask") -> None:
    """Run *check*, or wait for the run another task already started.

    Tasks can share a check (several services waiting on one "db-ready");
    only the first runs it, and `exec_chain` returns at once for the rest.
    """
    status = session.get_task_status(check)
    if session.is_allowed_to_run(check) or not status.is_started:
        await run_async(check.exec_chain(session))
        return
    while not (
        status.is_completed
        or status.is_permanently_failed
        or status.is_skipped
        or session.is_terminated
    ):
        await asyncio.sleep(_SHARED_CHECK_POLL_INTERVAL)


async def _has_action_failed_by_readiness(
    readiness_check_coros: "Sequence[Awaitable[object]]",
    action_coro: "asyncio.Task[object]",
) -> bool:
    """Await the readiness checks; True if the action has failed by then.

    A failed action ends the wait and overrides the checks. The checks fail
    fast among themselves, since HttpCheck/TcpCheck poll until they pass. A
    check's own failure is raised, and the checks never outlive this call.
    """
    checks = asyncio.ensure_future(gather_fail_fast(*readiness_check_coros))
    try:
        await asyncio.wait([checks, action_coro], return_when=asyncio.FIRST_COMPLETED)
        if has_failed(action_coro):
            return True
        try:
            await checks
        except Exception:
            if has_failed(action_coro):
                return True
            raise
        return has_failed(action_coro)
    finally:
        # Also consumes a failure the checks finished with, which the action's
        # failure took precedence over.
        checks.cancel()
        await asyncio.gather(checks, return_exceptions=True)
