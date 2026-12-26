from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from zrb.group.any_group import NodeNotFoundError
from zrb.runner.web_route.task_session_api_route import serve_task_session_api


@pytest.fixture
def app_deps():
    app = FastAPI()
    root_group = MagicMock()
    web_auth_config = MagicMock()
    session_state_logger = MagicMock()
    coroutines = []

    serve_task_session_api(
        app, root_group, web_auth_config, session_state_logger, coroutines
    )
    client = TestClient(app)
    return client, root_group, web_auth_config, session_state_logger, coroutines


@pytest.fixture
def mock_user():
    user = MagicMock()
    user.can_access_task.return_value = True
    return user


def test_create_new_task_session_api_not_found_node(app_deps, mock_user):
    client, root_group, _, _, _ = app_deps
    root_group.extract_node.side_effect = NodeNotFoundError

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.post("/api/v1/task-sessions/my/task", json={})
        assert response.status_code == 404


def test_create_new_task_session_api_forbidden(app_deps, mock_user):
    client, root_group, _, _, _ = app_deps
    mock_user.can_access_task.return_value = False

    from zrb.task.any_task import AnyTask

    mock_task = MagicMock(spec=AnyTask)
    root_group.extract_node.return_value = (mock_task, MagicMock(), ["sess1"])

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.post("/api/v1/task-sessions/my/task/sess1", json={})
        assert response.status_code == 403


def test_create_new_task_session_api_success(app_deps, mock_user):
    client, root_group, _, _, coroutines = app_deps

    from zrb.task.any_task import AnyTask

    mock_task = MagicMock(spec=AnyTask)
    mock_task.async_run = AsyncMock()
    root_group.extract_node.return_value = (mock_task, MagicMock(), [])

    with (
        patch(
            "zrb.runner.web_route.task_session_api_route.get_user_from_request",
            new_callable=AsyncMock,
            return_value=mock_user,
        ),
        patch("asyncio.create_task") as mock_create_task,
    ):

        mock_coro = MagicMock()
        mock_create_task.return_value = mock_coro
        response = client.post("/api/v1/task-sessions/my/task", json={"input1": "val1"})
        assert response.status_code == 200
        assert "session_name" in response.json()
        assert len(coroutines) == 1
        assert coroutines[0] == mock_coro
        # Named after its session, so a read of the log can tell it is live.
        assert mock_create_task.call_args.kwargs["name"] == (
            response.json()["session_name"]
        )

        # Clean up the unawaited coroutine to prevent RuntimeWarning
        coro = mock_create_task.call_args[0][0]
        coro.close()


def test_create_new_task_session_api_not_task(app_deps, mock_user):
    client, root_group, _, _, _ = app_deps
    root_group.extract_node.return_value = (MagicMock(), MagicMock(), [])

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.post("/api/v1/task-sessions/my/group", json={})
        assert response.status_code == 404


def test_get_task_session_api_list(app_deps, mock_user):
    client, root_group, _, session_state_logger, _ = app_deps

    from zrb.task.any_task import AnyTask

    mock_task = MagicMock(spec=AnyTask)
    mock_task.inputs = []
    root_group.extract_node.return_value = (mock_task, MagicMock(), ["list"])
    root_group.get_node_path.return_value = "my.task"

    from zrb.session_state_log.session_state_log import SessionStateLogList

    mock_list = SessionStateLogList(total=0, data=[])
    session_state_logger.list.return_value = mock_list

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.get("/api/v1/task-sessions/my/task/list")
        assert response.status_code == 200
        assert response.json()["total"] == 0


def test_get_task_session_api_read(app_deps, mock_user):
    client, root_group, _, session_state_logger, _ = app_deps

    from zrb.task.any_task import AnyTask

    mock_task = MagicMock(spec=AnyTask)
    mock_task.inputs = []
    root_group.extract_node.return_value = (mock_task, MagicMock(), ["sess1"])
    root_group.get_node_path.return_value = ["t1"]

    from zrb.session_state_log.session_state_log import SessionStateLog

    mock_log = SessionStateLog(
        name="sess1",
        start_time="2021-01-01T00:00:00",
        main_task_name="t1",
        path=["t1"],
        input={},
        final_result="",
        finished=True,
        log=[],
        task_status={},
    )
    session_state_logger.read.return_value = mock_log

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.get("/api/v1/task-sessions/my/task/sess1")
        assert response.status_code == 200
        assert response.json()["name"] == "sess1"
        assert response.json()["is_running"] is False


def test_get_task_session_api_read_foreign_session(app_deps, mock_user):
    """A session log recorded for another task must not be readable."""
    client, root_group, _, session_state_logger, _ = app_deps

    from zrb.task.any_task import AnyTask

    mock_task = MagicMock(spec=AnyTask)
    mock_task.inputs = []
    root_group.extract_node.return_value = (mock_task, MagicMock(), ["sess1"])
    root_group.get_node_path.return_value = ["this", "task"]

    from zrb.session_state_log.session_state_log import SessionStateLog

    mock_log = SessionStateLog(
        name="sess1",
        start_time="2021-01-01T00:00:00",
        main_task_name="other",
        path=["other", "task"],
        input={},
        final_result="secret-result",
        finished=True,
        log=[],
        task_status={},
    )
    session_state_logger.read.return_value = mock_log

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.get("/api/v1/task-sessions/my/task/sess1")
        assert response.status_code == 404


def test_get_task_session_api_read_missing_session(app_deps, mock_user):
    """A session name that does not resolve to a log yields 404, not 500."""
    client, root_group, _, session_state_logger, _ = app_deps

    from zrb.task.any_task import AnyTask

    mock_task = MagicMock(spec=AnyTask)
    mock_task.inputs = []
    root_group.extract_node.return_value = (mock_task, MagicMock(), ["nope"])
    root_group.get_node_path.return_value = ["t1"]
    session_state_logger.read.side_effect = FileNotFoundError("no such file")

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.get("/api/v1/task-sessions/my/task/nope")
        assert response.status_code == 404


def test_get_task_session_api_forbidden(app_deps, mock_user):
    client, root_group, _, _, _ = app_deps
    mock_user.can_access_task.return_value = False

    from zrb.task.any_task import AnyTask

    mock_task = MagicMock(spec=AnyTask)
    root_group.extract_node.return_value = (mock_task, MagicMock(), ["sess1"])

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.get("/api/v1/task-sessions/my/task/sess1")
        assert response.status_code == 403


def test_get_task_session_api_not_found(app_deps, mock_user):
    client, root_group, _, _, _ = app_deps
    root_group.extract_node.side_effect = NodeNotFoundError

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.get("/api/v1/task-sessions/my/task/sess1")
        assert response.status_code == 404


def test_get_task_session_api_not_task(app_deps, mock_user):
    client, root_group, _, _, _ = app_deps
    root_group.extract_node.return_value = (MagicMock(), MagicMock(), ["sess1"])

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.get("/api/v1/task-sessions/my/group/sess1")
        assert response.status_code == 404


def test_create_new_task_session_api_hides_a_cli_only_task(mock_user):
    """A CLI-only task cannot be started from the web, and the answer says
    only that the path is unknown."""
    from zrb.group.group import Group
    from zrb.task.base.base_task import BaseTask

    app = FastAPI()
    root_group = Group(name="root")
    root_group.add_task(BaseTask(name="serve", cli_only=True))
    coroutines = []
    serve_task_session_api(app, root_group, MagicMock(), MagicMock(), coroutines)

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = TestClient(app).post("/api/v1/task-sessions/serve", json={})

    assert response.status_code == 404
    assert response.json() == {"detail": "Not found"}
    assert coroutines == []


def test_get_task_session_api_without_session_hides_restricted_task(
    app_deps, mock_user
):
    """No session name answers 404 even for a restricted task, never 403."""
    client, root_group, _, _, _ = app_deps
    mock_user.can_access_task.return_value = False

    from zrb.task.any_task import AnyTask

    mock_task = MagicMock(spec=AnyTask)
    root_group.extract_node.return_value = (mock_task, MagicMock(), [])

    with patch(
        "zrb.runner.web_route.task_session_api_route.get_user_from_request",
        new_callable=AsyncMock,
        return_value=mock_user,
    ):
        response = client.get("/api/v1/task-sessions/my/task")
        assert response.status_code == 404


def test_create_new_task_session_api_refuses_a_non_string_input(app_deps):
    """A JSON `true` is not the string this route takes, and FastAPI says so
    with a 422 before a session starts on a value no input can parse."""
    client, _, _, _, coroutines = app_deps
    response = client.post("/api/v1/task-sessions/my/task", json={"flag": True})
    assert response.status_code == 422
    assert coroutines == []


@pytest.mark.asyncio
async def test_a_finished_run_is_forgotten_and_its_failure_is_read():
    """A failed run is retrieved, so the loop does not warn about it at shutdown."""
    import asyncio

    from zrb.runner.web_route.task_session_api_route import _settle_task_run

    async def fails():
        raise RuntimeError("run failed")

    task = asyncio.create_task(fails())
    coroutines = [task]
    await asyncio.wait([task])

    with patch("zrb.runner.web_route.task_session_api_route.CFG") as cfg:
        _settle_task_run(coroutines, task)

    assert coroutines == []
    cfg.LOGGER.warning.assert_called_once()
    assert "run failed" in cfg.LOGGER.warning.call_args.args[0]


@pytest.mark.asyncio
async def test_a_cancelled_run_is_forgotten_without_error():
    import asyncio

    from zrb.runner.web_route.task_session_api_route import _settle_task_run

    task = asyncio.create_task(asyncio.sleep(100))
    task.cancel()
    await asyncio.wait([task])
    coroutines = [task]

    _settle_task_run(coroutines, task)

    assert coroutines == []


def test_is_session_running_only_for_a_live_task_named_after_it():
    """An unfinished log whose run this server no longer holds is not running."""
    from zrb.runner.web_route.task_session_api_route import is_session_running

    live = MagicMock()
    live.get_name.return_value = "sess1"
    live.done.return_value = False
    done = MagicMock()
    done.get_name.return_value = "sess2"
    done.done.return_value = True

    assert is_session_running([live, done], "sess1") is True
    assert is_session_running([live, done], "sess2") is False
    assert is_session_running([live, done], "sess3") is False
