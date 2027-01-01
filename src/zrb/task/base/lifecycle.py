"""`BaseTask`'s run/cleanup entry points (`self._base_lifecycle`)."""

import asyncio
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.context.any_context import AnyContext
from zrb.context.print_fn import PrintFn
from zrb.context.shared_context import SharedContext
from zrb.session.any_session import AnySession
from zrb.session.session import Session
from zrb.util.run import gather_isolated, run_async

if TYPE_CHECKING:
    from zrb.task.base.base_task import BaseTask
    from zrb.task.base.context import BaseTaskContext

# Grace period a cancelled leftover task gets before the run reports it.
_CLEANUP_GRACE_PERIOD = 1.0


class BaseTaskLifecycle:
    """Drives a `BaseTask` run from process entry to session termination."""

    def __init__(self, task: "BaseTask", base_context: "BaseTaskContext") -> None:
        self._task = task
        self._base_context = base_context

    async def run_and_cleanup(
        self,
        session: AnySession | None = None,
        print_fn: PrintFn | None = None,
        str_kwargs: dict[str, str] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Run the task, then terminate the session and cancel leftover tasks."""
        task = self._task
        session = _ensure_session(session, print_fn)
        main_task_coro = asyncio.create_task(
            self.run_task_async(session, print_fn, str_kwargs, kwargs)
        )
        try:
            return await main_task_coro
        except (asyncio.CancelledError, KeyboardInterrupt) as e:
            task.get_ctx(session).log_warning(f"Run cancelled/interrupted: {e}")
            raise
        finally:
            await self._terminate_and_cancel(session, main_task_coro)

    async def run_task_async(
        self,
        session: AnySession | None = None,
        print_fn: PrintFn | None = None,
        str_kwargs: dict[str, str] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Seed the session's shared context and execute the root tasks."""
        session = _ensure_session(session, print_fn)
        # Envs first: an input default may read `ctx.env`.
        self._base_context.fill_shared_context_envs(session.shared_ctx)
        self._base_context.fill_shared_context_inputs(
            session.shared_ctx, str_kwargs, kwargs
        )
        return await self._task.exec_root_tasks(session)

    async def execute_root_tasks(self, session: AnySession):
        """Execute the main task's root tasks while logging session state."""
        task = self._task
        session.set_main_task(task)
        session.state_logger.write(session.as_state_log())
        ctx = task.get_ctx(session)
        wakeup = asyncio.Event()
        log_state_task = asyncio.create_task(self.log_session_state(session, wakeup))
        try:
            root_tasks = [
                t for t in session.get_root_tasks(task) if session.is_allowed_to_run(t)
            ]
            if not root_tasks:
                ctx.log_info("No root tasks to execute for this task.")
                session.terminate()
                return None
            await self._run_root_tasks(session, ctx, root_tasks)
            session.terminate()
            wakeup.set()
            if not log_state_task.done():
                await log_state_task
            ctx.log_info("Session finished.")
            return session.final_result
        except (asyncio.CancelledError, KeyboardInterrupt):
            ctx.log_warning("Session execution cancelled or interrupted.")
            raise
        finally:
            await self._finish_session_logging(session, log_state_task)
            ctx.log_debug(f"Final session state: {session}")

    async def log_session_state(
        self, session: AnySession, wakeup: asyncio.Event | None = None
    ):
        """Write the session state at 10 Hz until the session is terminated.

        Setting *wakeup* ends the current wait early.
        """
        task = self._task
        try:
            while not session.is_terminated:
                session.state_logger.write(session.as_state_log())
                await _wait_state_log_interval(wakeup)
            session.state_logger.write(session.as_state_log())
        except (asyncio.CancelledError, KeyboardInterrupt):
            try:
                session.state_logger.write(session.as_state_log())
            except (asyncio.CancelledError, KeyboardInterrupt):
                pass
            _safe_log_session_state(
                task, session, is_error=False, message="Session state logger cancelled."
            )
        except Exception as e:
            _safe_log_session_state(
                task,
                session,
                is_error=True,
                message=f"Error in session state logger: {e}",
            )

    async def _run_root_tasks(
        self, session: AnySession, ctx: AnyContext, root_tasks: list
    ) -> None:
        ctx.log_info(f"Executing {len(root_tasks)} root task(s)")
        await gather_isolated(
            *[run_async(root_task.exec_chain(session)) for root_task in root_tasks]
        )
        ctx.log_info("Waiting for deferred actions...")
        await session.wait_deferred()
        ctx.log_info("Deferred actions complete.")

    async def _finish_session_logging(
        self, session: AnySession, log_state_task: "asyncio.Task"
    ) -> None:
        if not session.is_terminated:
            session.terminate()
        if not log_state_task.done():
            log_state_task.cancel()
            try:
                await log_state_task
            except asyncio.CancelledError:
                pass
        session.state_logger.write(session.as_state_log())

    async def _terminate_and_cancel(
        self, session: AnySession, main_task_coro: "asyncio.Task"
    ) -> None:
        """Terminate the session, then cancel whatever the run left running."""
        task = self._task
        ctx = None
        try:
            if session and not session.is_terminated:
                ctx = task.get_ctx(session)
                ctx.log_info("Terminating session after run completion/error.")
                session.terminate()
            # The run's own task is in `all_tasks`: cancelling it aborts the
            # grace wait below, so the grace and its warning never run.
            pending = [
                t
                for t in asyncio.all_tasks()
                if t is not main_task_coro
                and t is not asyncio.current_task()
                and not t.done()
            ]
            if pending:
                ctx = task.get_ctx(session)
                ctx.log_debug(f"Cleaning up {len(pending)} pending asyncio tasks...")
                for t in pending:
                    t.cancel()
                await _await_cancelled(pending, ctx)
        except RuntimeError as cleanup_exc:
            if ctx is not None:
                ctx.log_warning(f"Error during task cleanup: {cleanup_exc}")


def _ensure_session(session: AnySession | None, print_fn: PrintFn | None) -> AnySession:
    if session is None:
        return Session(shared_ctx=SharedContext(print_fn=print_fn))
    return session


async def _wait_state_log_interval(wakeup: asyncio.Event | None) -> None:
    if wakeup is None:
        await asyncio.sleep(0.1)
        return
    try:
        async with asyncio.timeout(0.1):
            await wakeup.wait()
    except TimeoutError:
        pass


def _safe_log_session_state(
    task: "BaseTask", session: AnySession, *, is_error: bool, message: str
) -> None:
    try:
        ctx = task.get_ctx(session)
        if is_error:
            ctx.log_error(message)
        else:
            ctx.log_debug(message)
    except Exception as log_exc:
        CFG.LOGGER.debug(f"Session state logger cleanup failed: {log_exc}")


async def _await_cancelled(pending: list["asyncio.Task"], ctx: AnyContext) -> None:
    """Give *pending* the grace period, then cancel and report any survivor."""
    try:
        await asyncio.wait(pending, timeout=_CLEANUP_GRACE_PERIOD)
    except asyncio.CancelledError:
        pass
    except Exception as cleanup_exc:
        ctx.log_warning(f"Error during task cleanup: {cleanup_exc}")
        return
    leftover = [t for t in pending if not t.done()]
    if not leftover:
        return
    names = ", ".join(t.get_name() for t in leftover)
    ctx.log_warning(
        f"{len(leftover)} asyncio task(s) did not stop within "
        f"{_CLEANUP_GRACE_PERIOD}s: {names}"
    )
    for t in leftover:
        t.cancel()
