"""Tests for how chat_api_route.py answers a POSTed message: approval, question or turn."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from conftest import _mock_sm
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_approval_action_forwards_tool_call_id(client: AsyncClient):
    """An answer names the call it belongs to, so parallel approvals are told apart."""
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.is_waiting_for_edit.return_value = False
    _mock_sm.handle_approval_response.reset_mock()
    _mock_sm.handle_approval_response.return_value = {
        "handled": True,
        "type": "approval",
    }

    response = await client.post(
        "/api/v1/chat/sessions/test/messages",
        json={"message": "y", "isApprovalAction": True, "tool_call_id": "call-2"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "approval_handled"
    assert _mock_sm.handle_approval_response.call_args.kwargs["tool_call_id"] == (
        "call-2"
    )


@pytest.mark.asyncio
async def test_post_message_answers_a_waiting_ask_user(client: AsyncClient):
    """A tool blocked on `ask_user` gets the message as its answer, not a queued turn."""
    chat_ui = MagicMock()
    chat_ui.input.is_waiting_for_answer = True
    _mock_sm.get_session.return_value = MagicMock(chat_ui=chat_ui)
    _mock_sm.send_input = AsyncMock()

    response = await client.post(
        "/api/v1/chat/sessions/test/messages", json={"message": "blue"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "input_handled"
    chat_ui.input.submit_answer.assert_called_once_with("blue")
    _mock_sm.send_input.assert_not_called()


@pytest.mark.asyncio
async def test_post_message_to_a_full_input_queue_is_429(client: AsyncClient):
    _mock_sm.get_session.return_value = MagicMock(chat_ui=None)
    _mock_sm.send_input = AsyncMock(side_effect=asyncio.QueueFull)

    response = await client.post(
        "/api/v1/chat/sessions/test/messages", json={"message": "hi"}
    )

    assert response.status_code == 429
