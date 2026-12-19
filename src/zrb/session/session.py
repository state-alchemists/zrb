"""One run of a task graph, and the state every task in it shares.

It registers tasks and their contexts, keeps each task's status, decides which
task may run next, and awaits the coroutines a run defers — readiness monitoring
and actions alike. Persisting the run is `AnySessionStateLogger`'s."""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Coroutine, Iterator
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.context.any_shared_context import AnySharedContext
from zrb.context.context import AnyContext, Context
from zrb.group.any_group import AnyGroup
from zrb.session.any_session import AnySession
from zrb.session_state_logger.any_session_state_logger import AnySessionStateLogger

if TYPE_CHECKING:
    from zrb.session_state_log.session_state_log import (
        SessionStateLog,
        TaskStatusStateLog,
    )
    from zrb.task.any_task import AnyTask

from zrb.session_state_logger.session_state_logger_factory import session_state_logger
from zrb.task_status.task_status import TaskStatus
from zrb.util.cli.style import (
    BLUE,
    BRIGHT_BLUE,
    BRIGHT_CYAN,
    BRIGHT_GREEN,
    BRIGHT_MAGENTA,
    BRIGHT_YELLOW,
    CYAN,
    GREEN,
    ICONS,
    MAGENTA,
    YELLOW,
    remove_style,
)
from zrb.util.run import cancel_and_settle, gather_isolated, has_failed
from zrb.util.secret import SECRET_MASK
from zrb.util.string.conversion import to_snake_case
from zrb.util.string.name import get_random_name
from zrb.xcom.xcom import Xcom


class Session(AnySession):
    def __init__(
        self,
        shared_ctx: AnySharedContext,
        parent: AnySession | None = None,
        root_group: AnyGroup | None = None,
        state_logger: AnySessionStateLogger | None = None,
    ):
        """Hold the state of one execution run.

        Args:
            shared_ctx: Context carrying the inputs, envs, and xcom of this run.
            parent: Session that spawned this one, for a callback or sub-task.
                None for a top-level run.
            root_group: Group the executed task was resolved from, used to
                report task paths.
            state_logger: Sink persisting session state. Defaults to no
                persistence.
        """
        self._name = get_random_name()
        self._root_group = root_group
        self._state_logger = state_logger
        self._task_status: dict[AnyTask, TaskStatus] = {}
        self._upstreams: dict[AnyTask, list[AnyTask]] = {}
        self._downstreams: dict[AnyTask, list[AnyTask]] = {}
        self._unneeded_from: dict[AnyTask, set[AnyTask]] = {}
        self._context: dict[AnyTask, Context] = {}
        self._shared_ctx = shared_ctx
        self._shared_ctx.set_session(self)
        self._parent: AnySession | None = parent
        self._action_coros: dict[AnyTask, asyncio.Task[Any]] = {}
        self._monitoring_coros: dict[AnyTask, asyncio.Task[Any]] = {}
        self._coros: list[asyncio.Task[Any]] = []
        self._colors = itertools.cycle(
            [
                GREEN,
                YELLOW,
                BLUE,
                MAGENTA,
                CYAN,
                BRIGHT_GREEN,
                BRIGHT_YELLOW,
                BRIGHT_BLUE,
                BRIGHT_MAGENTA,
                BRIGHT_CYAN,
            ]
        )
        self._icons = itertools.cycle(ICONS)
        self._is_terminated = False
        self._main_task: AnyTask | None = None
        self._main_task_path: list[str] = []

    def __repr__(self):
        class_name = self.__class__.__name__
        name = self.name
        status = self._task_status
        shared_ctx = self.shared_ctx
        return f"<{class_name} name={name} status={status}, shared_ctx={shared_ctx}>"

    @property
    def name(self) -> str:
        return self._name

    @property
    def root_group(self) -> AnyGroup | None:
        return self._root_group

    @property
    def task_names(self) -> list[str]:
        return [task.name for task in self._task_status.keys()]

    @property
    def shared_ctx(self) -> AnySharedContext:
        return self._shared_ctx

    def terminate(self):
        self._is_terminated = True
        for task_status in list(self._task_status.values()):
            task_status.mark_as_terminated()
        for task in list(self._action_coros.values()):
            task.cancel()
        for task in list(self._monitoring_coros.values()):
            task.cancel()
        for task in list(self._coros):
            task.cancel()

    @property
    def is_terminated(self) -> bool:
        return self._is_terminated

    @property
    def parent(self) -> AnySession | None:
        return self._parent

    @property
    def task_path(self) -> list[str]:
        return self._main_task_path

    @property
    def final_result(self) -> Any:
        if self._main_task is None:
            return None
        xcom: Xcom = self.shared_ctx.xcom[self._main_task.name]
        # Latest value: a readiness-monitored task may have re-run.
        return xcom.get()

    @property
    def state_logger(self) -> AnySessionStateLogger:
        if self._state_logger is None:
            return session_state_logger
        return self._state_logger

    def set_main_task(self, main_task: AnyTask):
        self.register_task(main_task)
        self._main_task = main_task
        main_task_path = (
            None
            if self._root_group is None
            else self._root_group.get_node_path(main_task)
        )
        self._main_task_path = [] if main_task_path is None else main_task_path

    def as_state_log(self) -> "SessionStateLog":
        """Snapshot this session as a serializable log (polled by the web UI, persisted by the state logger)."""
        task_status_log, log_start_time = self._create_task_status_log()
        sanitized_input = self._sanitize_input()
        final_result = self.final_result

        return _state_log_models().SessionStateLog(
            name=self.name,
            start_time=log_start_time,
            main_task_name="" if self._main_task is None else self._main_task.name,
            path=self.task_path,
            final_result=(
                remove_style(f"{final_result}") if final_result is not None else ""
            ),
            finished=self.is_terminated,
            log=self.shared_ctx.shared_log,
            input=sanitized_input,
            task_status=task_status_log,
        )

    def get_ctx(self, task: AnyTask) -> AnyContext:
        self._register_single_task(task)
        return self._context[task]

    def defer_monitoring(
        self, task: AnyTask, coro: Coroutine[Any, Any, Any] | asyncio.Task[Any]
    ):
        self._register_single_task(task)
        self._monitoring_coros[task] = self._as_task(coro)

    def defer_action(
        self, task: AnyTask, coro: Coroutine[Any, Any, Any] | asyncio.Task[Any]
    ):
        self._register_single_task(task)
        scheduled = self._as_task(coro)
        if self._is_terminated:
            scheduled.cancel()
            return
        previous = self._action_coros.get(task)
        if previous is not None and previous is not scheduled and not previous.done():
            # Otherwise the old action is orphaned: never awaited or terminated.
            previous.cancel()
        self._action_coros[task] = scheduled

    def defer_coro(self, coro: Coroutine[Any, Any, Any] | asyncio.Task[Any]):
        scheduled = self._as_task(coro)
        if self._is_terminated:
            scheduled.cancel()
            return
        self._coros.append(scheduled)
        self._coros = [
            existing_coro
            for existing_coro in self._coros
            if not self._has_reaped_finished_coro(existing_coro)
        ]

    async def wait_deferred(self):
        await self._wait_deferred_action_and_monitoring()
        # Loop: a trigger callback can defer new coros while a batch is awaited.
        while self._coros:
            batch = self._coros
            self._coros = []
            await gather_isolated(*batch)

    def register_task(self, task: AnyTask):
        # Iterative to avoid recursion limits. `done` marks fully registered
        # subtrees so diamonds are walked once; a task reappearing on `path`
        # (the ancestor chain) is a cycle.
        done: set[int] = set()
        path: set[int] = set()

        def _children(t: AnyTask) -> Iterator[AnyTask]:
            yield from t.readiness_checks
            yield from t.successors
            yield from t.fallbacks
            yield from t.upstreams

        def _is_task_entered(t: AnyTask) -> bool:
            if id(t) in done:
                return False
            if id(t) in path:
                raise ValueError(
                    f"Circular task dependency detected involving '{t.name}'"
                )
            self._register_single_task(t)
            path.add(id(t))
            return True

        if not _is_task_entered(task):
            return
        stack = [(task, iter(_children(task)))]
        while stack:
            parent, children = stack[-1]
            try:
                child = next(children)
            except StopIteration:
                # Link edges post-order so an aborted (cyclic) walk leaves no
                # dangling edge.
                for upstream in parent.upstreams:
                    if parent not in self._downstreams[upstream]:
                        self._downstreams[upstream].append(parent)
                    if upstream not in self._upstreams[parent]:
                        self._upstreams[parent].append(upstream)
                done.add(id(parent))
                path.discard(id(parent))
                stack.pop()
                continue
            if not _is_task_entered(child):
                continue
            stack.append((child, iter(_children(child))))

    def get_root_tasks(self, task: AnyTask) -> list[AnyTask]:
        # Iterative pre-order walk: upstreams in declaration order, each once.
        visited: set[int] = set()
        root_tasks: list[AnyTask] = []
        stack = [task]
        while stack:
            current = stack.pop()
            if id(current) in visited:
                continue
            visited.add(id(current))
            upstreams = self._upstreams.get(current, [])
            if not upstreams:
                root_tasks.append(current)
            else:
                stack.extend(reversed(upstreams))
        return root_tasks

    def get_next_tasks(self, task: AnyTask) -> list[AnyTask]:
        self._register_single_task(task)
        return self._downstreams.get(task, [])

    def get_task_status(self, task: AnyTask) -> TaskStatus:
        self._register_single_task(task)
        return self._task_status[task]

    def is_allowed_to_run(self, task: AnyTask):
        """Whether ``task`` may run now: not ended, not skipped, upstreams done.

        A skipped task is refused here, not only where the skip was decided: a
        successor marked skipped by one upstream can be reached again from
        another upstream's chain, and running it there would execute an action
        the graph has already written off.
        """
        if self.is_terminated:
            return False
        self._register_single_task(task)
        task_status = self.get_task_status(task)
        if task_status.is_started or task_status.is_completed or task_status.is_skipped:
            return False
        unfulfilled_upstreams = [
            upstream
            for upstream in self._upstreams[task]
            if not self._task_status[upstream].allow_run_downstream
        ]
        return len(unfulfilled_upstreams) == 0

    def mark_as_unneeded_from(self, task: AnyTask, predecessor: AnyTask) -> None:
        """Record that *predecessor* no longer needs *task* to run.

        The write-off belongs to the edge: another predecessor may still need
        *task*, so its own status is left alone and only this pair is refused.
        """
        self._unneeded_from.setdefault(predecessor, set()).add(task)

    def is_needed_from(self, task: AnyTask, predecessor: AnyTask) -> bool:
        """Whether *predecessor* still needs *task* to run."""
        unneeded = self._unneeded_from.get(predecessor)
        return unneeded is None or task not in unneeded

    def _create_task_status_log(
        self,
    ) -> tuple[dict[str, "TaskStatusStateLog"], str]:
        """Flatten every task's status history and find the earliest timestamp."""
        task_status_log: dict[str, TaskStatusStateLog] = {}
        log_start_time = ""
        for task, task_status in self._task_status.items():
            history_log = [
                _state_log_models().TaskStatusHistoryStateLog(
                    status=status,
                    time=status_at.strftime("%Y-%m-%d %H:%M:%S.%f"),
                )
                for status, status_at in task_status.history
            ]
            if len(history_log) > 0 and (
                log_start_time == "" or history_log[0].time < log_start_time
            ):
                log_start_time = history_log[0].time
            task_status_log[task.name] = _state_log_models().TaskStatusStateLog(
                is_started=task_status.is_started,
                is_ready=task_status.is_ready,
                is_completed=task_status.is_completed,
                is_skipped=task_status.is_skipped,
                is_failed=task_status.is_failed,
                is_permanently_failed=task_status.is_permanently_failed,
                is_terminated=task_status.is_terminated,
                history=history_log,
            )
        return task_status_log, log_start_time

    def _sanitize_input(self) -> dict[str, Any]:
        """Mask secret input values and stringify non-JSON-serializable ones."""
        secret_names = self._get_secret_input_names()
        sanitized_input: dict[str, Any] = {}
        for key, value in self.shared_ctx.input.items():
            if key in secret_names:
                sanitized_input[key] = SECRET_MASK
                continue
            try:
                json.dumps(value)
                sanitized_input[key] = value
            except (TypeError, OverflowError):
                sanitized_input[key] = str(value)
        return sanitized_input

    def _get_secret_input_names(self) -> set[str]:
        """Collect names of secret inputs declared by every registered task.

        `BaseInput.update_shared_context` also stores a hyphenated input under
        its snake_case alias, so masking only the declared name would persist
        the value under the alias.
        """
        secret_names: set[str] = set()
        for task in self._task_status:
            for task_input in task.inputs:
                if not task_input.is_secret:
                    continue
                secret_names.add(task_input.name)
                secret_names.add(to_snake_case(task_input.name))
        return secret_names

    @staticmethod
    def _as_task(
        coro: Coroutine[Any, Any, Any] | asyncio.Task[Any],
    ) -> asyncio.Task[Any]:
        """Normalize a coro-or-task into a scheduled Task."""
        return coro if isinstance(coro, asyncio.Task) else asyncio.create_task(coro)

    def _has_reaped_finished_coro(self, coro: asyncio.Task[Any]) -> bool:
        """Return True when *coro* is done, logging its exception if any.

        Reading the exception avoids "Task exception was never retrieved".
        """
        if not coro.done():
            return False
        if not coro.cancelled():
            exc = coro.exception()
            if exc is not None:
                CFG.LOGGER.error(f"Deferred coroutine failed: {exc!r}")
        return True

    async def _wait_deferred_action_and_monitoring(self):
        # Watched together and fail fast: monitoring loops and long-running
        # actions never return on their own, so waiting on either group first
        # would hide a failure in the other. The dicts are re-read each round
        # because a monitor restarts its action under a new coro.
        while True:
            monitors = list(self._monitoring_coros.values())
            actions = list(self._action_coros.items())
            watched = monitors + [coro for _, coro in actions]
            failed = next((coro for coro in monitors if _has_stopped(coro)), None)
            if failed is None:
                failed = next(
                    (
                        coro
                        for task, coro in actions
                        if self._has_action_stopped(task, coro)
                    ),
                    None,
                )
            if failed is not None:
                await cancel_and_settle(watched)
                await failed
                return
            pending = [coro for coro in watched if not coro.done()]
            if not pending:
                return
            try:
                await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            except BaseException:
                await cancel_and_settle(watched)
                raise

    def _is_restartable(self, task: AnyTask) -> bool:
        # A monitor cancels its task's action to restart it; until the session
        # ends, that cancellation is not a failure.
        return task in self._monitoring_coros and not self._is_terminated

    def _has_action_stopped(self, task: AnyTask, coro: asyncio.Task[object]) -> bool:
        """Whether a watched action ended in a way the deferred wait must act on.

        A cancelled action counts unless a monitor will restart it, since that
        cancellation *is* the restart.
        """
        if has_failed(coro):
            return True
        return coro.cancelled() and not self._is_restartable(task)

    def _register_single_task(self, task: AnyTask):
        if task.name not in self._shared_ctx.xcom:
            self._shared_ctx.xcom[task.name] = Xcom([])
        if task not in self._context:
            self._context[task] = Context(
                shared_ctx=self._shared_ctx,
                task_name=task.name,
                color=self._get_color(task),
                icon=self._get_icon(task),
            )
        if task not in self._task_status:
            self._task_status[task] = TaskStatus()
        if task not in self._downstreams:
            self._downstreams[task] = []
        if task not in self._upstreams:
            self._upstreams[task] = []

    def _get_color(self, task: AnyTask) -> int:
        if task.color is not None:
            return task.color
        return next(self._colors)

    def _get_icon(self, task: AnyTask) -> str:
        if task.icon is not None:
            return task.icon
        return next(self._icons)


def _has_stopped(coro: asyncio.Task[object]) -> bool:
    """Whether a watched monitor ended in a way the deferred wait must act on.

    A monitor that raised has failed; one that was cancelled is the session
    being stopped, and the wait stops with it.
    """
    return has_failed(coro) or coro.cancelled()


def _state_log_models():
    # lazy: transitively heavy -- session_state_log declares pydantic models.
    from zrb.session_state_log import session_state_log

    return session_state_log
