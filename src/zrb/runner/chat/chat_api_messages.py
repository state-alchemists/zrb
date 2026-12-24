"""Handling a message POSTed to a chat session.

A message is an answer to a pending tool approval, an answer to a question a
tool is blocked on, or a new turn queued for the session.
"""

import asyncio
import json
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.runner.chat.chat_api_uploads import (
    get_attachments_problem,
    get_optional_text,
    is_string_list,
    read_json_body,
)
from zrb.runner.chat.chat_session_manager import ChatSessionManager

if TYPE_CHECKING:
    from fastapi import Request
    from fastapi.responses import JSONResponse


async def handle_post_chat_message(
    session_manager: ChatSessionManager,
    session_id: str,
    request: "Request",
) -> "JSONResponse":
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    data = await read_json_body(request)
    message = data.get("message", "")
    if not isinstance(message, (str, dict)):
        return JSONResponse(
            content={"error": "Field 'message' must be a string or an object"},
            status_code=400,
        )
    attachments = data.get("attachments")
    attachments_problem = get_attachments_problem(attachments)
    if attachments_problem is not None:
        return JSONResponse(content={"error": attachments_problem}, status_code=400)
    is_approval_action = data.get("isApprovalAction", False)
    tool_call_id = get_optional_text(data, "tool_call_id")

    CFG.LOGGER.info(
        f"POST message: is_approval_action={is_approval_action}, "
        f"is_json={isinstance(message, dict)}, message={str(message)[:100]}"
    )

    session = session_manager.get_session(session_id)
    if session is None:
        session = await session_manager.create_session(session_id=session_id)

    if is_approval_action:
        answered = _answer_approval_action(
            session_manager, session_id, message, tool_call_id
        )
        if answered is not None:
            return answered

    if isinstance(message, dict):
        message = json.dumps(message)
    if session.chat_ui is not None and session.chat_ui.input.is_waiting_for_answer:
        # A tool is blocked on `ask_user`: this message is its answer, not a
        # new turn. Queued as a turn it would wait behind the very run that
        # waits for it.
        CFG.LOGGER.info(f"Answering a waiting question: {message[:100]}")
        session.chat_ui.input.submit_answer(message)
        return JSONResponse(content={"status": "input_handled"})
    attachment_paths = attachments if is_string_list(attachments) else []
    return await _queue_message(session_manager, session_id, message, attachment_paths)


async def _queue_message(
    session_manager: ChatSessionManager,
    session_id: str,
    message: str,
    attachment_paths: list[str],
) -> "JSONResponse":
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    CFG.LOGGER.info(f"Sending to input queue: {message[:100]}")
    try:
        await session_manager.send_input(
            session_id, message, attachments=attachment_paths
        )
    except asyncio.QueueFull:
        return JSONResponse(
            content={"error": "Session input queue is full; try again shortly"},
            status_code=429,
        )
    return JSONResponse(content={"status": "sent"})


def _answer_approval_action(
    session_manager: ChatSessionManager,
    session_id: str,
    message: "str | dict[str, object]",
    tool_call_id: str | None,
) -> "JSONResponse | None":
    """Answer a pending approval with ``message``; a response when it was answered or refused, else None."""
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    is_json = isinstance(message, dict)
    # A dict never retries as is_json=False: handle_response would deny
    # the pending approval.
    if not is_json or session_manager.is_waiting_for_edit(session_id):
        approval_result = session_manager.handle_approval_response(
            session_id, message, is_json=is_json, tool_call_id=tool_call_id
        )
        if approval_result.get("handled"):
            return JSONResponse(
                content={
                    "status": "approval_handled",
                    "type": approval_result.get("type"),
                }
            )
    # Re-read: an unhandled claim above may have cleared a stale edit slot.
    if session_manager.is_waiting_for_edit(session_id):
        return JSONResponse(
            content={"error": "Waiting for edit response, send JSON args"},
            status_code=400,
        )
    if session_manager.has_pending_approvals(session_id):
        return JSONResponse(
            content={"error": "Pending tool approval, use y/n/e"},
            status_code=400,
        )
    return None
