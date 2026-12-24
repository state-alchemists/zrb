"""Finding the line of user code that declared a task."""

import inspect

from zrb.task.any_task import AnyTask

_MAKE_TASK_MODULE = "zrb.task.make_task"


def get_declaration_site(task: AnyTask) -> tuple[str, int]:
    """The file and line of the code that declared *task*.

    Skips the task's own `__init__` chain and `make_task`, so a failure names
    the user's `CmdTask(...)` or `@make_task` line and not a line inside zrb.
    """
    frame = inspect.currentframe()
    while frame is not None:
        if not _is_internal_frame(frame, task):
            return frame.f_code.co_filename, frame.f_lineno
        frame = frame.f_back
    return "unknown", 0


def _is_internal_frame(frame, task: AnyTask) -> bool:
    is_own_init = (
        frame.f_code.co_name == "__init__" and frame.f_locals.get("self") is task
    )
    return (
        frame.f_code is get_declaration_site.__code__
        or is_own_init
        or frame.f_globals.get("__name__") == _MAKE_TASK_MODULE
    )
