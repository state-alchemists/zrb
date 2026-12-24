"""Turning a session's live state into the fields of a `SessionStateLog`."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from zrb.task_status.task_status import TaskStatus
from zrb.util.secret import SECRET_MASK
from zrb.util.string.conversion import to_snake_case

if TYPE_CHECKING:
    from zrb.session_state_log.session_state_log import TaskStatusStateLog
    from zrb.task.any_task import AnyTask


def create_task_status_logs(
    task_statuses: Mapping[AnyTask, TaskStatus],
) -> tuple[dict[str, TaskStatusStateLog], str]:
    """Flatten every task's status history and find the earliest timestamp."""
    models = state_log_models()
    task_status_log: dict[str, TaskStatusStateLog] = {}
    log_start_time = ""
    for task, task_status in task_statuses.items():
        history_log = [
            models.TaskStatusHistoryStateLog(
                status=status,
                time=status_at.strftime("%Y-%m-%d %H:%M:%S.%f"),
            )
            for status, status_at in task_status.history
        ]
        if len(history_log) > 0 and (
            log_start_time == "" or history_log[0].time < log_start_time
        ):
            log_start_time = history_log[0].time
        task_status_log[task.name] = models.TaskStatusStateLog(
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


def sanitize_input(
    input_map: Mapping[str, object], tasks: Iterable[AnyTask]
) -> dict[str, Any]:
    """Mask secret input values and stringify non-JSON-serializable ones."""
    secret_names = _get_secret_input_names(tasks)
    sanitized_input: dict[str, Any] = {}
    for key, value in input_map.items():
        if key in secret_names:
            sanitized_input[key] = SECRET_MASK
            continue
        try:
            json.dumps(value)
            sanitized_input[key] = value
        except (TypeError, OverflowError):
            sanitized_input[key] = str(value)
    return sanitized_input


def state_log_models():
    # lazy: transitively heavy -- session_state_log declares pydantic models.
    from zrb.session_state_log import session_state_log

    return session_state_log


def _get_secret_input_names(tasks: Iterable[AnyTask]) -> set[str]:
    """Collect names of secret inputs declared by every registered task.

    `BaseInput.update_shared_context` also stores a hyphenated input under its
    snake_case alias, so masking only the declared name would persist the value
    under the alias.
    """
    secret_names: set[str] = set()
    for task in tasks:
        for task_input in task.inputs:
            if not task_input.is_secret:
                continue
            secret_names.add(task_input.name)
            secret_names.add(to_snake_case(task_input.name))
    return secret_names
