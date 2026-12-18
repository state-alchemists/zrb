"""`BaseTask`: the task record every task type extends — its name, dependency
wiring, retries and readiness settings.

Its parts are composed onto the instance and named in their own modules:
`self._base_context`, `self._base_execution`, `self._base_lifecycle`,
`self._base_monitoring` and `self._base_operators`.
"""

import asyncio
import inspect
from collections.abc import Callable, Sequence
from typing import Any, overload

from zrb.attr.tpl import Tpl
from zrb.attr.type import BoolAttr
from zrb.config.config import CFG
from zrb.context.any_context import AnyContext
from zrb.context.print_fn import PrintFn
from zrb.context.shared_context import SharedContext
from zrb.env.any_env import AnyEnv
from zrb.input.any_input import AnyInput
from zrb.session.any_session import AnySession
from zrb.session.session import Session
from zrb.task.any_task import AnyTask
from zrb.task.base.context import BaseTaskContext
from zrb.task.base.execution import BaseTaskExecution
from zrb.task.base.lifecycle import BaseTaskLifecycle
from zrb.task.base.monitoring import BaseTaskMonitoring
from zrb.task.base.operators import BaseTaskOperators
from zrb.util.string.conversion import to_snake_case

# `make_task` builds the task on behalf of the code that decorates a function.
_MAKE_TASK_MODULE = "zrb.task.make_task"


class BaseTask(AnyTask):
    """The concrete `AnyTask`: an action plus dependency wiring, retries and
    an optional readiness check. `CmdTask` and `LLMTask` override the action.
    """

    def __init__(
        self,
        name: str,
        *,
        color: int | None = None,
        icon: str | None = None,
        description: str | None = None,
        cli_only: bool = False,
        input: Sequence[AnyInput | None] | AnyInput | None = None,
        env: Sequence[AnyEnv | None] | AnyEnv | None = None,
        action: str | Tpl | Callable[[AnyContext], Any] | None = None,
        execute_condition: BoolAttr = True,
        retries: int = 2,
        retry_period: float = 0,
        retry_if: Callable[[BaseException], bool] | None = None,
        readiness_check: Sequence[AnyTask] | AnyTask | None = None,
        readiness_check_delay: float | None = None,
        readiness_check_period: float | None = 5,
        readiness_failure_threshold: int | None = 1,
        readiness_timeout: float | None = None,
        monitor_readiness: bool = False,
        upstream: Sequence[AnyTask] | AnyTask | None = None,
        fallback: Sequence[AnyTask] | AnyTask | None = None,
        successor: Sequence[AnyTask] | AnyTask | None = None,
        print_fn: PrintFn | None = None,
    ):
        """Define a task.

        Args:
            name: Task name. Also the CLI sub-command name, so prefer
                kebab-case (`build-image`).
            color: ANSI foreground color code for this task's log prefix, one
                of `zrb.util.cli.style.VALID_COLORS` (30-37, 90-97); any other
                value prints uncolored. Defaults to the next color in the
                session's rotating palette.
            icon: Single-character emoji or glyph shown beside log lines.
            description: Help text shown by `zrb <group> <task> --help`.
                Defaults to `name`.
            cli_only: When True, hide this task from the web UI and expose it
                only on the CLI. Use for tasks that need a TTY.
            input: Input(s) prompted for before the task runs. Accepts a single
                `AnyInput` or a sequence. Inputs of upstream tasks are merged in
                automatically, so declare only what this task adds.
            env: Environment variable(s) visible to this task, as a single
                `AnyEnv` or a sequence.
            action: What the task does. Either a callable taking the task
                context, a literal string returned as the task's result, or a
                `Tpl` rendered against the context. Subclasses (`CmdTask`,
                `LLMTask`) supply their own and ignore this.
            execute_condition: Whether the task should run at all. A bool, or a
                `Tpl`/callable evaluated against the context at runtime; a
                falsy result marks the task skipped, not failed.
            retries: Number of *additional* attempts after a failure. The
                default of 2 means up to 3 total attempts.
            retry_period: Seconds to wait between retry attempts.
            retry_if: Predicate called with the exception; a falsy result fails
                the task without further retries. `None` retries every failure.
            readiness_check: Task(s) that must succeed before this task is
                considered ready. Presence of any check turns this into a
                long-running task: `run` returns once the checks pass, while
                the action keeps running in the background.
            readiness_check_delay: Seconds to wait after starting the action
                before the first readiness check. `None` uses
                `CFG.TASK_READINESS_DELAY` (500ms).
            readiness_check_period: Seconds between readiness checks once
                monitoring, i.e. when `monitor_readiness` is True.
            readiness_failure_threshold: Consecutive failed monitoring checks
                after which the action is cancelled and restarted. Read only
                while `monitor_readiness` is True.
            readiness_timeout: Seconds the readiness checks may take. Past it,
                the initial wait fails the task, and a monitoring round counts
                as one failure toward `readiness_failure_threshold`. `None`
                uses `CFG.TASK_READINESS_TIMEOUT` (60s); `0` or negative
                removes the cap.
            monitor_readiness: When True, keep re-running readiness checks after
                the task is ready and restart the action if they start failing.
            upstream: Task(s) that must complete before this one starts.
                Equivalent to `other >> this`.
            fallback: Task(s) to run if this task ultimately fails.
            successor: Task(s) to run after this task succeeds.
            print_fn: Callable receiving this task's output lines. Defaults to
                printing to stdout.
        """
        # Attached to raised exceptions by `exec_action`.
        self.__decl_file, self.__decl_line = _declaration_site(self)

        self._name = name
        self._color = color
        self._icon = icon
        self._description = description
        self._cli_only = cli_only
        self._inputs = input
        self._envs = env
        self._retries = retries
        self._retry_period = retry_period
        self._retry_if = retry_if
        self._upstreams = self._ensure_task_list(upstream)
        self._fallbacks = self._ensure_task_list(fallback)
        self._successors = self._ensure_task_list(successor)
        self._readiness_checks = self._ensure_task_list(readiness_check)
        self._readiness_check_delay = readiness_check_delay
        self._readiness_check_period = readiness_check_period
        self._readiness_failure_threshold = readiness_failure_threshold
        self._readiness_timeout = readiness_timeout
        self._monitor_readiness = monitor_readiness
        self._execute_condition = execute_condition
        self._action = action
        self._print_fn = print_fn

        self._base_context = BaseTaskContext(self)
        self._base_execution = BaseTaskExecution(self)
        self._base_lifecycle = BaseTaskLifecycle(self, self._base_context)
        self._base_monitoring = BaseTaskMonitoring(self, self._base_execution)
        self._base_execution.set_monitoring(self._base_monitoring)
        self._base_operators = BaseTaskOperators(self)

    def __repr__(self):
        return f"<{self.__class__.__name__} name={self.name}>"

    @overload
    def __rshift__(self, other: AnyTask) -> AnyTask: ...

    @overload
    def __rshift__(self, other: Sequence[AnyTask]) -> Sequence[AnyTask]: ...

    def __rshift__(
        self, other: AnyTask | Sequence[AnyTask]
    ) -> AnyTask | Sequence[AnyTask]:
        return self._base_operators.handle_rshift(other)

    def __lshift__(self, other: AnyTask | Sequence[AnyTask]) -> AnyTask:
        return self._base_operators.handle_lshift(other)

    @property
    def name(self) -> str:
        """The task's name, as used on the CLI."""
        return self._name

    @property
    def color(self) -> int | None:
        """ANSI foreground color code for this task's log prefix, if one was set."""
        return self._color

    @property
    def icon(self) -> str | None:
        """Glyph shown beside this task's log lines, if one was set."""
        return self._icon

    @property
    def description(self) -> str:
        """Help text for this task, falling back to its name."""
        return self._description if self._description is not None else self.name

    @property
    def is_cli_only(self) -> bool:
        """Whether this task is hidden from the web UI."""
        return self._cli_only

    @property
    def execute_condition(self):
        """The unevaluated run condition: a bool, template string, or callable."""
        return self._execute_condition

    @property
    def retries(self) -> int:
        """Additional attempts allowed after a failure (default 2)."""
        return self._retries if self._retries is not None else 2

    @property
    def retry_period(self) -> float:
        """Seconds to wait between retry attempts."""
        return self._retry_period if self._retry_period is not None else 0

    @property
    def retry_if(self) -> "Callable[[BaseException], bool] | None":
        """Predicate gating retries; `None` retries every failure."""
        return self._retry_if

    @property
    def readiness_check_delay(self) -> float:
        """Seconds to wait after the action starts before checking readiness."""
        if self._readiness_check_delay is not None:
            return self._readiness_check_delay
        return CFG.TASK_READINESS_DELAY / 1000

    @property
    def readiness_check_period(self) -> float:
        """Seconds between readiness checks while monitoring (default 5)."""
        return (
            self._readiness_check_period
            if self._readiness_check_period is not None
            else 5.0
        )

    @property
    def readiness_failure_threshold(self) -> int:
        """Failed monitoring checks in a row before the action restarts (default 1)."""
        return (
            self._readiness_failure_threshold
            if self._readiness_failure_threshold is not None
            else 1
        )

    @readiness_failure_threshold.setter
    def readiness_failure_threshold(self, value: int) -> None:
        self._readiness_failure_threshold = value

    @property
    def readiness_timeout(self) -> float:
        """Seconds the readiness checks may take; non-positive disables the cap."""
        if self._readiness_timeout is not None:
            return self._readiness_timeout
        return CFG.TASK_READINESS_TIMEOUT / 1000

    @property
    def monitor_readiness(self) -> bool:
        """Whether readiness keeps being re-checked after the task is ready."""
        return self._monitor_readiness if self._monitor_readiness is not None else False

    @property
    def action(self):
        """The raw action: a callable, a literal string, a `Tpl`, or None."""
        return self._action

    @property
    def own_envs(self) -> list[AnyEnv]:
        """Environment variables declared on this task, excluding upstreams'."""
        if self._envs is None:
            return []
        if isinstance(self._envs, AnyEnv):
            return [self._envs]
        return [env for env in self._envs if env is not None]

    @property
    def own_inputs(self) -> list[AnyInput]:
        """Inputs declared on this task, excluding upstreams'."""
        if self._inputs is None:
            return []
        if isinstance(self._inputs, AnyInput):
            return [self._inputs]
        return [task_input for task_input in self._inputs if task_input is not None]

    @property
    def envs(self) -> list[AnyEnv]:
        """This task's environment variables, merged with those of its upstreams."""
        return self._base_context.get_combined_envs(task_envs=self._envs)

    @property
    def inputs(self) -> list[AnyInput]:
        """This task's inputs, merged with those of its upstreams."""
        return self._base_context.get_combined_inputs(task_inputs=self._inputs)

    @property
    def fallbacks(self) -> list[AnyTask]:
        """Tasks to run if this task ultimately fails."""
        return self._fallbacks

    def append_fallback(self, fallbacks: "AnyTask | Sequence[AnyTask]"):
        """Appends fallback tasks, ensuring no duplicates."""
        self._append_unique_tasks(fallbacks, self._fallbacks)

    @property
    def successors(self) -> list[AnyTask]:
        """Tasks to run after this task succeeds."""
        return self._successors

    def append_successor(self, successors: "AnyTask | Sequence[AnyTask]"):
        """Appends successor tasks, ensuring no duplicates."""
        self._append_unique_tasks(successors, self._successors)

    @property
    def readiness_checks(self) -> list[AnyTask]:
        """Tasks that must succeed before this task is considered ready."""
        return self._readiness_checks

    def append_readiness_check(self, readiness_checks: "AnyTask | Sequence[AnyTask]"):
        """Appends readiness check tasks, ensuring no duplicates."""
        self._append_unique_tasks(readiness_checks, self._readiness_checks)

    @property
    def upstreams(self) -> list[AnyTask]:
        """Tasks that must complete before this one starts."""
        return self._upstreams

    def append_upstream(self, upstreams: "AnyTask | Sequence[AnyTask]"):
        """Appends upstream tasks, ensuring no duplicates."""
        self._append_unique_tasks(upstreams, self._upstreams)

    def get_ctx(self, session: AnySession) -> AnyContext:
        """Build the context this task's action receives within `session`."""
        return self._base_context.create_context(session)

    def run(
        self,
        session: AnySession | None = None,
        str_kwargs: dict[str, str] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Synchronously run the task and its dependencies.

        Uses `asyncio.run()`, so calling it inside a running event loop raises
        RuntimeError; use `async_run` there. A Ctrl+C / cancellation returns
        None instead of raising.

        Args:
            session: Session to run in. A new one is created when omitted.
            str_kwargs: Input values as raw strings, parsed like CLI arguments.
            kwargs: Input values as already-typed Python objects.

        Returns:
            The result of the main task's action.
        """
        try:
            return asyncio.run(
                self._base_lifecycle.run_and_cleanup(
                    session=session,
                    print_fn=self._print_fn,
                    str_kwargs=str_kwargs,
                    kwargs=kwargs,
                )
            )
        except (asyncio.CancelledError, KeyboardInterrupt):
            # At this process-entry boundary cancellation means the user
            # asked to stop.
            return None

    async def async_run(
        self,
        session: AnySession | None = None,
        str_kwargs: dict[str, str] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Run the task and its dependencies from inside an async context.

        Args:
            session: Session to run in. A new one is created when omitted.
            str_kwargs: Input values as raw strings, parsed the way CLI
                arguments are.
            kwargs: Input values as already-typed Python objects.

        Returns:
            The result of the main task's action.
        """
        return await self._base_lifecycle.run_task_async(
            session=session,
            print_fn=self._print_fn,
            str_kwargs=str_kwargs,
            kwargs=kwargs,
        )

    async def exec_root_tasks(self, session: AnySession):
        """Run the dependency graph's roots, then cascade down to this task.

        Execution entry point used by the runners. Prefer `run`/`async_run`
        unless you are driving a session yourself.
        """
        return await self._base_lifecycle.execute_root_tasks(session)

    async def exec_chain(self, session: AnySession):
        """Run this task, then its successors, in order."""
        return await self._base_execution.execute_task_chain(session)

    async def exec(self, session: AnySession):
        """Run this task's own action, assuming upstreams already completed.

        Handles readiness checks, retries, and fallbacks. It does not run
        upstreams — `exec_root_tasks` does that.
        """
        return await self._base_execution.execute_task_action(session)

    async def exec_action(self, ctx: AnyContext) -> Any:
        """Run `_exec_action`, noting this task's declaration site on errors.

        Kept outside `_exec_action` because subclasses override that without
        calling `super()`.
        """
        try:
            return await self._exec_action(ctx)
        except (KeyboardInterrupt, GeneratorExit):
            raise
        except BaseException as e:
            e.add_note(f"Task: {self.name} ({self.__decl_file}:{self.__decl_line})")
            raise e

    def to_function(self) -> Callable[..., Any]:
        """Wrap this task as a plain Python function.

        The function takes one snake_case keyword argument per task input and
        carries a generated `__name__`, `__doc__`, and `__signature__`.

        Returns:
            A callable running this task in a fresh session and returning its
            result.
        """

        def task_runner_fn(**kwargs) -> Any:
            task_kwargs = self._get_func_kwargs(kwargs)
            shared_ctx = SharedContext(print_fn=self._print_fn)
            session = Session(shared_ctx=shared_ctx)
            return self.run(session=session, kwargs=task_kwargs)

        task_runner_fn.__doc__ = self._create_fn_docstring()
        setattr(task_runner_fn, "__signature__", self._create_fn_signature())
        task_runner_fn.__name__ = self.name
        return task_runner_fn

    def _ensure_task_list(
        self, tasks: AnyTask | Sequence[AnyTask] | None
    ) -> list[AnyTask]:
        """Normalize a task or a sequence of tasks into a list.

        Checks `Sequence` rather than `AnyTask` so duck-typed tasks count as one
        task; `str`/`bytes` are rejected since they are sequences too.
        """
        if tasks is None:
            return []
        if isinstance(tasks, (str, bytes)):
            raise TypeError(f"Expected a task or a sequence of tasks, got {tasks!r}")
        if isinstance(tasks, Sequence):
            self._reject_task_names(tasks)
            return list(tasks)
        return [tasks]

    def _reject_task_names(self, tasks: Sequence[AnyTask]) -> None:
        """Fail fast on `upstream=["build"]` instead of deep in the dependency walk."""
        for task in tasks:
            if isinstance(task, (str, bytes)):
                raise TypeError(
                    f"{self._name}: expected a task object, got the name {task!r}. "
                    "A task is referenced by object, not by name: write [build], "
                    "not ['build']."
                )

    def _append_unique_tasks(
        self, items: "AnyTask | Sequence[AnyTask]", target: "list[AnyTask]"
    ) -> None:
        """Appends tasks to target list, skipping duplicates."""
        to_add = self._ensure_task_list(items)
        for item in to_add:
            if item not in target:
                target.append(item)

    async def _exec_action(self, ctx: AnyContext) -> Any:
        """Run the task's action; subclasses override this."""
        return await self._base_execution.run_default_action(ctx)

    def _get_func_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        fn_kwargs = {}
        for inp in self.inputs:
            snake_input_name = to_snake_case(inp.name)
            if snake_input_name in kwargs:
                fn_kwargs[inp.name] = kwargs[snake_input_name]
        return fn_kwargs

    def _create_fn_docstring(self) -> str:
        stub_shared_ctx = SharedContext(print_fn=self._print_fn)
        doc = f"{self.description}\n\n"
        if len(self.inputs) > 0:
            doc += "Args:\n"
            for inp in self.inputs:
                default = inp.get_default_str(stub_shared_ctx)
                doc += f"    {inp.name}: {inp.description} (default: {default})\n"
        return doc

    def _create_fn_signature(self) -> inspect.Signature:
        # KEYWORD_ONLY: `task_runner_fn(**kwargs)` takes no positional argument.
        return inspect.Signature(
            [
                inspect.Parameter(
                    name=to_snake_case(inp.name),
                    kind=inspect.Parameter.KEYWORD_ONLY,
                )
                for inp in self.inputs
            ]
        )


def _declaration_site(task: "BaseTask") -> tuple[str, int]:
    """The file and line of the code that declared *task*.

    Skips the task's own `__init__` chain and `make_task`, so a failure names
    the user's `CmdTask(...)` or `@make_task` line and not a line inside zrb.
    """
    frame = inspect.currentframe()
    while frame is not None:
        is_own_init = (
            frame.f_code.co_name == "__init__" and frame.f_locals.get("self") is task
        )
        is_this_helper = frame.f_code is _declaration_site.__code__
        if not (
            is_this_helper
            or is_own_init
            or frame.f_globals.get("__name__") == _MAKE_TASK_MODULE
        ):
            return frame.f_code.co_filename, frame.f_lineno
        frame = frame.f_back
    return "unknown", 0
