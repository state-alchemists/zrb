"""Normalizing and extending the task lists a `BaseTask` holds."""

from collections.abc import Sequence

from zrb.task.any_task import AnyTask


def ensure_task_list(
    tasks: AnyTask | Sequence[AnyTask] | None, owner_name: str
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
        _reject_task_names(tasks, owner_name)
        return list(tasks)
    return [tasks]


def append_unique_tasks(
    items: AnyTask | Sequence[AnyTask],
    target: list[AnyTask],
    owner_name: str,
) -> None:
    """Appends tasks to the target list, skipping duplicates."""
    for item in ensure_task_list(items, owner_name):
        if item not in target:
            target.append(item)


def _reject_task_names(tasks: Sequence[AnyTask], owner_name: str) -> None:
    """Fail fast on `upstream=["build"]` instead of deep in the dependency walk."""
    for task in tasks:
        if isinstance(task, (str, bytes)):
            raise TypeError(
                f"{owner_name}: expected a task object, got the name {task!r}. "
                "A task is referenced by object, not by name: write [build], "
                "not ['build']."
            )
