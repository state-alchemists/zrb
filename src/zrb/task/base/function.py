"""Wrapping a task as a plain Python function."""

import inspect
from collections.abc import Callable
from typing import Any

from zrb.context.print_fn import PrintFn
from zrb.context.shared_context import SharedContext
from zrb.session.session import Session
from zrb.task.any_task import AnyTask
from zrb.util.string.conversion import to_snake_case


def create_task_function(
    task: AnyTask, print_fn: PrintFn | None = None
) -> Callable[..., object]:
    """A function that runs *task* in a fresh session.

    It takes one snake_case keyword argument per task input and carries a
    generated `__name__`, `__doc__` and `__signature__`.
    """

    def task_runner_fn(**kwargs) -> Any:
        session = Session(shared_ctx=SharedContext(print_fn=print_fn))
        return task.run(session=session, kwargs=_get_input_kwargs(task, kwargs))

    task_runner_fn.__doc__ = _create_docstring(task, print_fn)
    setattr(task_runner_fn, "__signature__", _create_signature(task))
    task_runner_fn.__name__ = task.name
    return task_runner_fn


def _get_input_kwargs(task: AnyTask, kwargs: dict[str, Any]) -> dict[str, Any]:
    input_kwargs = {}
    for task_input in task.inputs:
        snake_input_name = to_snake_case(task_input.name)
        if snake_input_name in kwargs:
            input_kwargs[task_input.name] = kwargs[snake_input_name]
    return input_kwargs


def _create_docstring(task: AnyTask, print_fn: PrintFn | None) -> str:
    stub_shared_ctx = SharedContext(print_fn=print_fn)
    doc = f"{task.description}\n\n"
    if len(task.inputs) > 0:
        doc += "Args:\n"
        for task_input in task.inputs:
            default = task_input.get_default_str(stub_shared_ctx)
            doc += (
                f"    {task_input.name}: {task_input.description} "
                f"(default: {default})\n"
            )
    return doc


def _create_signature(task: AnyTask) -> inspect.Signature:
    """Keyword-only: `task_runner_fn(**kwargs)` takes no positional argument."""
    return inspect.Signature(
        [
            inspect.Parameter(
                name=to_snake_case(task_input.name),
                kind=inspect.Parameter.KEYWORD_ONLY,
            )
            for task_input in task.inputs
        ]
    )
