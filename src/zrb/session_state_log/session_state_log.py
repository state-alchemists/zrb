"""The serializable shape of one session's state.

One model per level: a task's status, its history, the session itself, and a page
of sessions. Building these from a live session is `Session.as_state_log`'s;
writing and reading them is a state logger's."""

from typing import Any

from pydantic import BaseModel


class TaskStatusHistoryStateLog(BaseModel):
    status: str
    time: str


class TaskStatusStateLog(BaseModel):
    history: list[TaskStatusHistoryStateLog]
    is_started: bool
    is_ready: bool
    is_completed: bool
    is_skipped: bool
    is_failed: bool
    is_permanently_failed: bool
    is_terminated: bool


class SessionStateLog(BaseModel):
    name: str
    start_time: str
    main_task_name: str
    path: list[str]
    input: dict[str, Any]
    final_result: str
    finished: bool
    log: list[str]
    task_status: dict[str, TaskStatusStateLog]


class SessionStateLogList(BaseModel):
    total: int
    data: list[SessionStateLog]
