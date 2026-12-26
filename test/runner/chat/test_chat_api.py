"""Tests for chat_api_route.py."""

import asyncio
import json
import os
import sys
import tempfile as tempfile_module
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from conftest import _mock_sm
from httpx import AsyncClient

from zrb.runner.chat.chat_api_route import save_uploaded_attachment


@pytest.mark.asyncio
async def test_list_sessions(client: AsyncClient):
    _mock_sm.get_sessions.return_value = []
    _mock_sm.get_sessions_count.return_value = 0
    response = await client.get("/api/v1/chat/sessions")
    assert response.status_code == 200
    data = response.json()
    assert "sessions" in data
    assert isinstance(data["sessions"], list)


@pytest.mark.asyncio
async def test_list_sessions_clamps_a_non_positive_limit(client: AsyncClient):
    """A zero page size must not divide by zero; it asks for one session."""
    _mock_sm.get_sessions.return_value = []
    _mock_sm.get_sessions_count.return_value = 3

    response = await client.get("/api/v1/chat/sessions?limit=0")

    assert response.status_code == 200
    data = response.json()
    assert data["limit"] == 1
    assert data["total_pages"] == 3
    _mock_sm.get_sessions.assert_called_with(page=1, limit=1)


@pytest.mark.asyncio
async def test_create_session(client: AsyncClient):
    mock_session = MagicMock()
    mock_session.session_id = "test-s"
    mock_session.session_name = "test-n"
    _mock_sm.create_session = AsyncMock(return_value=mock_session)

    response = await client.post("/api/v1/chat/sessions", json={})
    assert response.status_code == 200
    data = response.json()
    assert "session_id" in data


@pytest.mark.asyncio
async def test_delete_session(client: AsyncClient):
    _mock_sm.remove_session = AsyncMock(return_value=True)
    response = await client.delete("/api/v1/chat/sessions/test")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_session_status(client: AsyncClient):
    _mock_sm.get_session.return_value = None
    response = await client.get("/api/v1/chat/sessions/none/status")
    assert response.status_code == 200
    assert response.json()["exists"] is False


@pytest.mark.asyncio
async def test_approval_endpoint(client: AsyncClient):
    _mock_sm.get_pending_approvals.return_value = []
    _mock_sm.is_waiting_for_edit.return_value = False
    response = await client.get("/api/v1/chat/sessions/test/approval")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_get_messages(client: AsyncClient):
    _mock_sm.get_messages.return_value = [{"role": "user", "content": "hi"}]
    response = await client.get("/api/v1/chat/sessions/test/messages")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_get_messages_passes_a_tool_rows_full_form(client: AsyncClient):
    """The page expands a tool row to its full form, so the API must send it."""
    _mock_sm.get_messages.return_value = [
        {"role": "tool_call", "content": "short", "detail": "long"},
        {"role": "user", "content": "hi", "detail": None},
    ]
    response = await client.get("/api/v1/chat/sessions/test/messages")
    tool_row, user_row = response.json()["messages"]
    assert tool_row["detail"] == "long"
    assert "detail" not in user_row


@pytest.mark.asyncio
async def test_post_message_creates_session(client: AsyncClient):
    _mock_sm.get_session.return_value = None
    mock_session = MagicMock(chat_ui=None)
    _mock_sm.create_session = AsyncMock(return_value=mock_session)
    _mock_sm.send_input = AsyncMock()

    response = await client.post(
        "/api/v1/chat/sessions/new-session-xyz/messages", json={"message": "Hello"}
    )
    assert response.status_code == 200
    assert response.json().get("status") == "sent"


@pytest.fixture
def uploaded_png(tmp_path, monkeypatch) -> str:
    """A file the upload handler wrote, in an upload dir under `tmp_path`."""
    monkeypatch.setattr(tempfile_module, "tempdir", str(tmp_path))
    return save_uploaded_attachment("test", "a.png", b"\x89PNG\r\n\x1a\n")


@pytest.mark.asyncio
async def test_post_message_forwards_attachments(client: AsyncClient, uploaded_png):
    """Attachment paths in the request body reach send_input as a kwarg."""
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.send_input = AsyncMock()

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": "look", "attachments": [uploaded_png]},
    )

    assert response.status_code == 200
    assert _mock_sm.send_input.await_args.kwargs["attachments"] == [uploaded_png]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"attachments": []}, {"attachments": None}])
async def test_post_message_defaults_attachments_to_empty_list(
    client: AsyncClient, body
):
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.send_input = AsyncMock()

    response = await client.post(
        "/api/v1/chat/sessions/test/messages", json={"message": "hi", **body}
    )

    assert response.status_code == 200
    assert _mock_sm.send_input.await_args.kwargs["attachments"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("attachments", [0, False, "", {}])
async def test_post_message_rejects_falsy_attachments_that_are_not_a_list(
    client: AsyncClient, attachments
):
    """Falsy values that are not a list are rejected, not coerced into `[]`."""
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.send_input = AsyncMock()

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": "look", "attachments": attachments},
    )

    assert response.status_code == 400
    assert "attachments" in response.json()["error"]
    _mock_sm.send_input.assert_not_called()


async def _post_attachment_path(client: AsyncClient, path: str):
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.send_input = AsyncMock()
    return await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": "look", "attachments": [path]},
    )


@pytest.mark.asyncio
async def test_post_message_rejects_a_path_outside_the_upload_dir(
    client: AsyncClient, uploaded_png, tmp_path
):
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"\x89PNG\r\n\x1a\n")

    response = await _post_attachment_path(client, str(outside))

    assert response.status_code == 400
    assert "upload" in response.json()["error"]
    _mock_sm.send_input.assert_not_called()


@pytest.mark.asyncio
async def test_post_message_rejects_dotdot_traversal_out_of_the_upload_dir(
    client: AsyncClient, uploaded_png, tmp_path
):
    (tmp_path / "outside.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    # <upload root>/<session>/../../outside.png
    traversal = os.path.join(os.path.dirname(uploaded_png), "..", "..", "outside.png")

    response = await _post_attachment_path(client, traversal)

    assert response.status_code == 400
    _mock_sm.send_input.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")
async def test_post_message_rejects_a_symlink_out_of_the_upload_dir(
    client: AsyncClient, uploaded_png, tmp_path
):
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"\x89PNG\r\n\x1a\n")
    link = os.path.join(os.path.dirname(uploaded_png), "link.png")
    os.symlink(outside, link)

    response = await _post_attachment_path(client, link)

    assert response.status_code == 400
    _mock_sm.send_input.assert_not_called()


@pytest.mark.asyncio
async def test_post_message_rejects_an_upload_path_that_is_not_a_file(
    client: AsyncClient, uploaded_png
):
    missing = os.path.join(os.path.dirname(uploaded_png), "missing.png")

    response = await _post_attachment_path(client, missing)

    assert response.status_code == 400
    _mock_sm.send_input.assert_not_called()


@pytest.mark.asyncio
async def test_post_message_rejects_a_path_with_a_nul_byte(
    client: AsyncClient, uploaded_png
):
    response = await _post_attachment_path(client, uploaded_png + "\0.png")

    assert response.status_code == 400
    _mock_sm.send_input.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [None, 123, 1.5, ["a"], True])
async def test_post_message_rejects_a_non_string_message(client: AsyncClient, message):
    """A malformed `message` returns 400."""
    response = await client.post(
        "/api/v1/chat/sessions/test/messages", json={"message": message}
    )

    assert response.status_code == 400
    assert "message" in response.json()["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("attachments", [5, "abc", [1], [None], {"path": "/a.png"}])
async def test_post_message_rejects_attachments_that_are_not_a_list_of_strings(
    client: AsyncClient, attachments
):
    """Queued attachments are joined into a string, so a malformed entry would
    raise inside the session loop and end it; the request is refused instead."""
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.send_input = AsyncMock()

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": "look", "attachments": attachments},
    )

    assert response.status_code == 400
    assert "attachments" in response.json()["error"]
    _mock_sm.send_input.assert_not_called()


@pytest.mark.asyncio
async def test_approval_action_json_edit_handled(client: AsyncClient):
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.is_waiting_for_edit.return_value = True
    _mock_sm.handle_approval_response.return_value = {"handled": True, "type": "edit"}

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": {"key": "value"}, "isApprovalAction": True},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "approval_handled"


@pytest.mark.asyncio
async def test_approval_action_waiting_edit_non_json_returns_400(client: AsyncClient):
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.is_waiting_for_edit.return_value = True
    _mock_sm.handle_approval_response.return_value = {"handled": False}

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": "not a dict", "isApprovalAction": True},
    )

    assert response.status_code == 400
    assert "JSON" in response.json()["error"]


@pytest.mark.asyncio
async def test_unhandled_json_edit_is_never_retried_as_a_text_response(
    client: AsyncClient,
):
    """A missed edit must not be retried as text."""
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.is_waiting_for_edit.return_value = True
    _mock_sm.has_pending_approvals.return_value = True
    _mock_sm.handle_approval_response.reset_mock()
    _mock_sm.handle_approval_response.return_value = {
        "handled": False,
        "error": "No pending edit request",
    }

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": {"key": "value"}, "isApprovalAction": True},
    )

    assert response.status_code == 400
    calls = _mock_sm.handle_approval_response.call_args_list
    assert len(calls) == 1, "the dict was retried in text mode"
    assert calls[0].kwargs["is_json"] is True


@pytest.mark.asyncio
async def test_approval_action_dict_without_pending_edit_falls_through_to_send(
    client: AsyncClient,
):
    """A dict without a pending edit remains an ordinary message."""
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.is_waiting_for_edit.return_value = False
    _mock_sm.has_pending_approvals.return_value = False
    _mock_sm.handle_approval_response.reset_mock()
    _mock_sm.send_input = AsyncMock()

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": {"hello": "world"}, "isApprovalAction": True},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "sent"
    _mock_sm.handle_approval_response.assert_not_called()
    _mock_sm.send_input.assert_awaited_once()
    assert json.loads(_mock_sm.send_input.await_args.args[1]) == {"hello": "world"}


@pytest.mark.asyncio
async def test_approval_action_pending_but_not_handled_returns_400(client: AsyncClient):
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.is_waiting_for_edit.return_value = False
    _mock_sm.handle_approval_response.return_value = {"handled": False}
    _mock_sm.has_pending_approvals.return_value = True

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": "y", "isApprovalAction": True},
    )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_approval_endpoint_returns_editing_args(client: AsyncClient):
    _mock_sm.get_pending_approvals.return_value = []
    _mock_sm.is_waiting_for_edit.return_value = True
    _mock_sm.get_editing_args.return_value = {"k": "v"}

    response = await client.get("/api/v1/chat/sessions/test/approval")

    assert response.status_code == 200
    assert response.json()["editing_args"] == {"k": "v"}


@pytest.mark.asyncio
async def test_delete_missing_session_returns_404(client: AsyncClient):
    _mock_sm.remove_session = AsyncMock(return_value=False)
    response = await client.delete("/api/v1/chat/sessions/ghost")
    assert response.status_code == 404
    assert "not found" in response.json()["error"].lower()


@pytest.mark.asyncio
async def test_get_messages_serializes_timestamp(client: AsyncClient):
    """Messages with a timestamp get string-converted in the response."""
    _mock_sm.get_messages.return_value = [
        {"role": "user", "content": "hi", "timestamp": "2026-01-01T00:00:00"}
    ]
    response = await client.get("/api/v1/chat/sessions/test/messages")
    assert response.status_code == 200
    msg = response.json()["messages"][0]
    assert msg["timestamp"] == "2026-01-01T00:00:00"


@pytest.mark.asyncio
async def test_post_message_dict_is_json_serialized(client: AsyncClient):
    """A non-approval dict message gets json.dumps'd before send_input."""
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.send_input = AsyncMock()
    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": {"hello": "world"}, "isApprovalAction": False},
    )
    assert response.status_code == 200
    sent_msg = _mock_sm.send_input.call_args[0][1]
    assert json.loads(sent_msg) == {"hello": "world"}


@pytest.mark.asyncio
async def test_routes_forbid_user_without_task_access(client: AsyncClient):
    """Users without access receive 403 before task execution."""
    no_access_user = MagicMock()
    no_access_user.can_access_task.return_value = False
    mock_task = MagicMock()

    with (
        patch(
            "zrb.runner.chat.chat_api_route.get_user_from_request",
            new=AsyncMock(return_value=no_access_user),
        ),
        patch(
            "zrb.runner.chat.chat_api_route.get_llm_chat_task",
            new=AsyncMock(return_value=mock_task),
        ),
    ):
        endpoints = [
            ("get", "/api/v1/chat/sessions"),
            ("post", "/api/v1/chat/sessions"),
            ("delete", "/api/v1/chat/sessions/test"),
            ("get", "/api/v1/chat/sessions/test/messages"),
            ("post", "/api/v1/chat/sessions/test/messages"),
            ("get", "/api/v1/chat/sessions/test/approval"),
            ("get", "/api/v1/chat/sessions/test/streaming"),
            ("get", "/api/v1/chat/sessions/test/status"),
        ]
        for method, url in endpoints:
            call = getattr(client, method)
            response = await call(url) if method != "post" else await call(url, json={})
            assert response.status_code == 403, f"{method} {url} was not forbidden"


@pytest.mark.asyncio
async def test_routes_allow_user_with_task_access(client: AsyncClient):
    """A user who can access the chat task is allowed through (no 403)."""
    ok_user = MagicMock()
    ok_user.can_access_task.return_value = True
    mock_task = MagicMock()
    _mock_sm.get_session.return_value = None

    with (
        patch(
            "zrb.runner.chat.chat_api_route.get_user_from_request",
            new=AsyncMock(return_value=ok_user),
        ),
        patch(
            "zrb.runner.chat.chat_api_route.get_llm_chat_task",
            new=AsyncMock(return_value=mock_task),
        ),
    ):
        response = await client.get("/api/v1/chat/sessions/test/status")
        assert response.status_code == 200


@pytest.mark.asyncio
async def test_cleared_stale_edit_slot_is_not_reported_as_still_waiting(
    client: AsyncClient,
):
    """A stale edit slot is not reported as pending."""
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    # True on the pre-call read, False afterwards: the stale slot was cleared.
    _mock_sm.is_waiting_for_edit.side_effect = [True, False]
    _mock_sm.has_pending_approvals.return_value = True
    _mock_sm.handle_approval_response.return_value = {
        "handled": False,
        "error": "No pending edit request",
    }

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": {"key": "value"}, "isApprovalAction": True},
    )

    _mock_sm.is_waiting_for_edit.side_effect = None
    assert response.status_code == 400
    assert "send JSON args" not in response.json()["error"]
    assert "y/n/e" in response.json()["error"]
