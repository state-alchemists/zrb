"""`/api/v1/task-sessions/{path}`: start a run, read one run's log, or list the runs of a task.

A started run is held in the app's coroutine list so shutdown can cancel it.
A served log is trimmed to the inputs the task declares, and one recorded for
another task is a 404.
"""

import asyncio
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.config.web_auth_config import WebAuthConfig
from zrb.context.shared_context import SharedContext
from zrb.group.any_group import AnyGroup
from zrb.runner.web_schema.session import NewSessionResponse, TaskSessionResponse
from zrb.runner.web_util.error_response import create_error_response
from zrb.runner.web_util.task_lookup import find_task
from zrb.runner.web_util.user import get_user_from_request
from zrb.session.session import Session
from zrb.session_state_log.session_state_log import SessionStateLog, SessionStateLogList
from zrb.session_state_logger.any_session_state_logger import AnySessionStateLogger
from zrb.task.any_task import AnyTask

if TYPE_CHECKING:
    from fastapi import FastAPI

_TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


def serve_task_session_api(
    app: "FastAPI",
    root_group: AnyGroup,
    web_auth_config: WebAuthConfig,
    session_state_logger: AnySessionStateLogger,
    coroutines: list,
) -> None:
    # lazy: heavy third-party
    from fastapi import Query, Request

    @app.post("/api/v1/task-sessions/{path:path}")
    async def create_new_task_session_api(
        path: str,
        request: Request,
        inputs: dict[str, str],
    ) -> "NewSessionResponse":
        """
        Create a new session for the task at *path*.
        """
        user = await get_user_from_request(web_auth_config, request)
        found = find_task(root_group, path)
        # FastAPI returns a Response directly; the model annotation only
        # drives response_model for the success path.
        if found is None:
            return create_error_response(404)  # pyright: ignore[reportReturnType]
        task, residual_args = found
        if not user.can_access_task(task):
            return create_error_response(403)  # pyright: ignore[reportReturnType]
        if residual_args and residual_args[0]:
            return create_error_response(404)  # pyright: ignore[reportReturnType]
        return _start_task_session(root_group, coroutines, task, inputs)

    @app.get(
        "/api/v1/task-sessions/{path:path}",
        response_model=TaskSessionResponse | SessionStateLogList,
    )
    async def get_task_session_api(
        path: str,
        request: Request,
        min_start_query: str = Query(default=None, alias="from"),
        max_start_query: str = Query(default=None, alias="to"),
        page: int = Query(default=0, alias="page"),
        limit: int = Query(default=CFG.WEB_TASK_SESSION_PAGE_SIZE, alias="limit"),
    ) -> "TaskSessionResponse | SessionStateLogList":
        """
        Get an existing session, or list the task's sessions.
        """
        user = await get_user_from_request(web_auth_config, request)
        found = find_task(root_group, path)
        # A task path without a session name answers 404 before the access
        # check, so it does not reveal that a restricted task exists.
        if found is None or not found[1]:
            return create_error_response(404)  # pyright: ignore[reportReturnType]
        task, residual_args = found
        if not user.can_access_task(task):
            return create_error_response(403)  # pyright: ignore[reportReturnType]
        if residual_args[0] == "list":
            return _list_task_sessions(  # pyright: ignore[reportReturnType]
                root_group,
                session_state_logger,
                task,
                (min_start_query, max_start_query),
                (page, limit),
            )
        session_state_log = read_task_session_state_log(
            session_state_logger, residual_args[0]
        )
        if session_state_log is None or not is_session_for_task(
            root_group, task, session_state_log
        ):
            return create_error_response(404)  # pyright: ignore[reportReturnType]
        sanitized = sanitize_session_state_log(task, session_state_log)
        return TaskSessionResponse(
            **sanitized.model_dump(),
            is_running=is_session_running(coroutines, session_state_log.name),
        )


def read_task_session_state_log(
    session_state_logger: AnySessionStateLogger, session_name: str
) -> "SessionStateLog | None":
    """Read a session log, mapping any storage/validation failure to None."""
    try:
        return session_state_logger.read(session_name)
    except (OSError, ValueError):
        # ValueError covers JSON decode errors and pydantic's ValidationError.
        return None


def is_session_running(coroutines: list, session_name: str) -> bool:
    """Whether this server still runs *session_name*: its task is named after it."""
    return any(
        coro.get_name() == session_name and not coro.done() for coro in coroutines
    )


def is_session_for_task(
    root_group: AnyGroup, task: AnyTask, session_state_log: "SessionStateLog"
) -> bool:
    """Check that the log was recorded for the task named in the URL."""
    return session_state_log.path == (root_group.get_node_path(task) or [])


def sanitize_session_state_log_list(
    task: AnyTask, session_state_log_list: "SessionStateLogList"
) -> "SessionStateLogList":
    return SessionStateLogList(
        total=session_state_log_list.total,
        data=[
            sanitize_session_state_log(task, data)
            for data in session_state_log_list.data
        ],
    )


def sanitize_session_state_log(
    task: AnyTask, session_state_log: "SessionStateLog"
) -> "SessionStateLog":
    """Drop the session's snake_case input aliases, keeping the original names."""
    enhanced_inputs = session_state_log.input
    real_inputs = {}
    for real_input in task.inputs:
        real_input_name = real_input.name
        # A foreign log may lack some of this task's inputs.
        real_inputs[real_input_name] = enhanced_inputs.get(real_input_name, "")
    return SessionStateLog(
        name=session_state_log.name,
        start_time=session_state_log.start_time,
        main_task_name=session_state_log.main_task_name,
        path=session_state_log.path,
        input=real_inputs,
        final_result=session_state_log.final_result,
        finished=session_state_log.finished,
        log=session_state_log.log,
        task_status=session_state_log.task_status,
    )


def _settle_task_run(coroutines: list, done: "asyncio.Task") -> None:
    """Forget a finished run and read its outcome, so a failure is not left unretrieved.

    The run records its own failure in the session log; nobody awaits the task.
    """
    if done in coroutines:
        coroutines.remove(done)
    if not done.cancelled() and done.exception() is not None:
        CFG.LOGGER.warning(f"Task session run failed: {done.exception()!r}")


def _start_task_session(
    root_group: AnyGroup, coroutines: list, task: AnyTask, inputs: dict[str, str]
) -> "NewSessionResponse":
    shared_ctx = SharedContext(is_web_mode=True)
    session = Session(shared_ctx=shared_ctx, root_group=root_group)
    # Named after the session, so a read of its log can tell it is still live.
    coro = asyncio.create_task(
        task.async_run(session, str_kwargs=inputs), name=session.name
    )
    coroutines.append(coro)
    coro.add_done_callback(lambda done: _settle_task_run(coroutines, done))
    return NewSessionResponse(session_name=session.name)


def _list_task_sessions(
    root_group: AnyGroup,
    session_state_logger: AnySessionStateLogger,
    task: AnyTask,
    start_range: tuple[str | None, str | None],
    page_window: tuple[int, int],
):
    """The task's sessions started inside the time range, or a 400 for a bad range."""
    min_start_query, max_start_query = start_range
    page, limit = page_window
    try:
        max_start_time = (
            datetime.now()
            if max_start_query is None
            else datetime.strptime(max_start_query, _TIMESTAMP_FORMAT)
        )
        min_start_time = (
            max_start_time - timedelta(hours=1)
            if min_start_query is None
            else datetime.strptime(min_start_query, _TIMESTAMP_FORMAT)
        )
    except ValueError:
        return create_error_response(
            400, "Invalid 'from'/'to' timestamp; expected 'YYYY-MM-DD HH:MM:SS'"
        )
    task_path = root_group.get_node_path(task)
    return sanitize_session_state_log_list(
        task,
        session_state_logger.list(
            task_path or [], min_start_time, max_start_time, page, limit
        ),
    )
