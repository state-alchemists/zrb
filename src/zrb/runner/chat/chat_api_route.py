"""The `/api/v1/chat` endpoints: session list, transcript, uploads, messages, approvals and the stream.

Running a message is `chat_session_runner`'s, the event stream is
`sse_stream`'s and what a session holds is `chat_session_manager`'s. An upload
lands in a per-session directory under the temp root, and an attachment path
outside that root is refused.
"""

import asyncio
import json
import os
from typing import TYPE_CHECKING, cast

from zrb.config.config import CFG
from zrb.config.web_auth_config import WebAuthConfig
from zrb.group.any_group import AnyGroup, NodeNotFoundError
from zrb.llm.contracts.util.attachment import check_attachment_bytes, get_media_type
from zrb.llm.orchestration.subagent.manager.manager import sub_agent_manager
from zrb.runner.chat.chat_api_uploads import (
    get_attachments_problem,
    get_optional_text,
    is_string_list,
    read_json_body,
    save_uploaded_attachment,
)
from zrb.runner.chat.chat_session_manager import (
    ChatSessionManager,
    parse_delegated_session,
)
from zrb.runner.chat.chat_session_runner import run_chat_session
from zrb.runner.chat.http_chat import HTTPChatApprovalChannel
from zrb.runner.chat.sse_stream import SSEStreamResponse
from zrb.runner.web_util.user import get_user_from_request
from zrb.task.any_task import AnyTask

if TYPE_CHECKING:
    from fastapi import FastAPI, Request, UploadFile
    from fastapi.responses import JSONResponse

    from zrb.llm.orchestration.task.chat.task import LLMChatTask


async def get_llm_chat_task(root_group: AnyGroup) -> "LLMChatTask | None":
    """The registered `llm chat` task, which `extract_node` can only hand back
    as a node: the path names a task, and this is the one it names.

    Resolved as the web sees the tree, so a project that shadows `llm chat`
    with a `cli_only` task does not get it served to browsers by this route.
    """
    try:
        task, _, _ = root_group.extract_node(["llm", "chat"], web_only=True)
        return cast("LLMChatTask", task)
    except NodeNotFoundError:
        return None


async def resolve_llm_chat_task_for_session(
    session_id: str, root_group: AnyGroup
) -> "tuple[LLMChatTask | None, str]":
    """Return the task to drive *session_id*, and the message to broadcast if none.

    A delegated sub-agent session id (`{parent}-sub-{agent_name}-{agent_id}`)
    resumes with that sub-agent's own task instead of the shared `llm chat`.
    """
    delegated = parse_delegated_session(session_id)
    if delegated is not None:
        agent_name = delegated[1]
        llm_chat = sub_agent_manager.create_llm_chat_task(agent_name)
        not_found_msg = (
            f"[ERROR] Cannot resume sub-agent '{agent_name}' — its definition "
            "no longer exists, or it was built from a pre-built agent "
            "instance that cannot be resumed this way."
        )
        return llm_chat, not_found_msg
    llm_chat = await get_llm_chat_task(root_group)
    not_found_msg = (
        "[ERROR] LLM chat task not found. "
        f"Please ensure '{CFG.ROOT_GROUP_NAME} llm chat' is registered."
    )
    return llm_chat, not_found_msg


def serve_chat_api(  # noqa: C901 -- closure-inflated factory; radon score <= 4
    app: "FastAPI",
    root_group: AnyGroup,
    web_auth_config: WebAuthConfig,
) -> None:
    # lazy: heavy third-party
    from fastapi import File, Request, UploadFile

    session_manager = ChatSessionManager.get_instance_sync()

    @app.get("/api/v1/chat/sessions")
    async def list_chat_sessions(
        request: Request,
        page: int = 1,
        limit: int | None = None,
    ) -> "JSONResponse":
        if (
            forbidden := await _require_auth(web_auth_config, root_group, request)
        ) is not None:
            return forbidden
        return await _handle_list_chat_sessions(session_manager, page, limit)

    @app.post("/api/v1/chat/sessions")
    async def create_chat_session(request: Request) -> "JSONResponse":
        if (
            forbidden := await _require_auth(web_auth_config, root_group, request)
        ) is not None:
            return forbidden
        return await _handle_create_chat_session(session_manager, request)

    @app.delete("/api/v1/chat/sessions/{session_id}")
    async def delete_chat_session(
        session_id: str,
        request: Request,
    ) -> "JSONResponse":
        if (
            forbidden := await _require_auth(web_auth_config, root_group, request)
        ) is not None:
            return forbidden
        return await _handle_delete_chat_session(session_manager, session_id)

    @app.get("/api/v1/chat/sessions/{session_id}/messages")
    async def get_chat_messages(
        session_id: str,
        request: Request,
    ) -> "JSONResponse":
        if (
            forbidden := await _require_auth(web_auth_config, root_group, request)
        ) is not None:
            return forbidden
        return await _handle_get_chat_messages(session_manager, session_id)

    @app.post("/api/v1/chat/sessions/{session_id}/attachments")
    async def upload_chat_attachment(
        session_id: str,
        request: Request,
        file: UploadFile = File(...),
    ) -> "JSONResponse":
        if (
            forbidden := await _require_auth(web_auth_config, root_group, request)
        ) is not None:
            return forbidden
        return await _handle_upload_chat_attachment(session_id, file)

    @app.post("/api/v1/chat/sessions/{session_id}/messages")
    async def post_chat_message(
        session_id: str,
        request: Request,
    ) -> "JSONResponse":
        if (
            forbidden := await _require_auth(web_auth_config, root_group, request)
        ) is not None:
            return forbidden
        return await _handle_post_chat_message(session_manager, session_id, request)

    @app.get("/api/v1/chat/sessions/{session_id}/approval")
    async def get_pending_approval(
        session_id: str,
        request: Request,
    ) -> "JSONResponse":
        if (
            forbidden := await _require_auth(web_auth_config, root_group, request)
        ) is not None:
            return forbidden
        return await _handle_get_pending_approval(session_manager, session_id)

    @app.get("/api/v1/chat/sessions/{session_id}/streaming")
    async def stream_chat(
        session_id: str,
        request: Request,
    ) -> "SSEStreamResponse":
        if (
            forbidden := await _require_auth(web_auth_config, root_group, request)
        ) is not None:
            return forbidden  # pyright: ignore[reportReturnType]
        return await _handle_stream_chat(session_manager, root_group, session_id)

    @app.get("/api/v1/chat/sessions/{session_id}/status")
    async def get_session_status(
        session_id: str,
        request: Request,
    ) -> "JSONResponse":
        if (
            forbidden := await _require_auth(web_auth_config, root_group, request)
        ) is not None:
            return forbidden
        return await _handle_get_session_status(session_manager, session_id)


async def _get_registered_chat_task(root_group: AnyGroup) -> "AnyTask | None":
    """The `llm chat` task as the tree holds it, hidden or not.

    `get_llm_chat_task` answers what a browser may be *served*, so it answers
    nothing for a `cli_only` override. Authorisation has to ask what is
    registered instead, or a hidden task is indistinguishable from a project
    that never declared one.
    """
    try:
        task, _, _ = root_group.extract_node(["llm", "chat"])
        return cast("AnyTask", task)
    except NodeNotFoundError:
        return None


async def _require_auth(
    web_auth_config: WebAuthConfig,
    root_group: AnyGroup,
    request: "Request",
) -> "JSONResponse | None":
    """Return a 403 response unless the requester may use ``llm chat``.

    Returns ``None`` when allowed, or when no chat task is registered at all.

    A task that exists but is kept off the web is **forbidden**, not absent:
    restricted is an authorisation answer, and this is where it is given.
    """
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    user = await get_user_from_request(web_auth_config, request)
    llm_chat = await get_llm_chat_task(root_group)
    if llm_chat is None:
        if await _get_registered_chat_task(root_group) is not None:
            return JSONResponse(content={"detail": "Forbidden"}, status_code=403)
        return None
    if not user.can_access_task(llm_chat):
        return JSONResponse(content={"detail": "Forbidden"}, status_code=403)
    return None


async def _handle_list_chat_sessions(
    session_manager: ChatSessionManager,
    page: int,
    limit: int | None,
) -> "JSONResponse":
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    # A page size of zero or less cannot describe a page: the route accepts
    # it from the query string and the config fields accept it from the
    # environment. Clamp rather than divide by zero or slice with a negative
    # step.
    page = max(1, page)
    limit = max(1, CFG.WEB_API_PAGE_SIZE if limit is None else limit)
    sessions = session_manager.get_sessions(page=page, limit=limit)
    total = session_manager.get_sessions_count()
    return JSONResponse(
        content={
            "sessions": sessions,
            "page": page,
            "limit": limit,
            "total": total,
            "total_pages": (total + limit - 1) // limit if total > 0 else 1,
        }
    )


async def _handle_create_chat_session(
    session_manager: ChatSessionManager,
    request: "Request",
) -> "JSONResponse":
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    data = await read_json_body(request)
    session_id = get_optional_text(data, "session_id")
    session_name = get_optional_text(data, "session_name")
    session = await session_manager.create_session(
        session_id=session_id, session_name=session_name
    )
    return JSONResponse(
        content={
            "session_id": session.session_id,
            "session_name": session.session_name,
        }
    )


async def _handle_delete_chat_session(
    session_manager: ChatSessionManager,
    session_id: str,
) -> "JSONResponse":
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    removed = await session_manager.remove_session(session_id)
    if removed:
        return JSONResponse(content={"success": True})
    return JSONResponse(content={"error": "Session not found"}, status_code=404)


async def _handle_get_chat_messages(
    session_manager: ChatSessionManager,
    session_id: str,
) -> "JSONResponse":
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    messages = session_manager.get_messages(session_id)
    serializable_messages = []
    for msg in messages:
        msg_dict: dict[str, object] = {
            "role": msg.get("role", "unknown"),
            "content": msg.get("content", ""),
        }
        if msg.get("live_context"):
            msg_dict["live_context"] = msg["live_context"]
        if "timestamp" in msg and msg["timestamp"]:
            msg_dict["timestamp"] = str(msg["timestamp"])
        serializable_messages.append(msg_dict)
    return JSONResponse(content={"messages": serializable_messages})


async def _handle_upload_chat_attachment(
    session_id: str,
    file: "UploadFile",
) -> "JSONResponse":
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    filename = file.filename or "attachment"
    media_type = get_media_type(filename)
    if not media_type:
        return JSONResponse(
            content={"error": f"Unsupported file type: {filename}"},
            status_code=400,
        )
    # Read one byte past the cap so an oversized upload is never read in full.
    limit = CFG.LLM_MAX_ATTACHMENT_BYTES
    if limit > 0:
        data = await file.read(limit + 1)
        if len(data) > limit:
            return JSONResponse(
                content={"error": f"File too large (limit {limit} bytes)"},
                status_code=400,
            )
    else:
        data = await file.read()
    rejection = check_attachment_bytes(data, media_type)
    if rejection:
        return JSONResponse(content={"error": f"File {rejection}"}, status_code=400)
    try:
        path = save_uploaded_attachment(session_id, filename, data)
    except ValueError as invalid:
        return JSONResponse(content={"error": str(invalid)}, status_code=400)
    except OSError as failure:
        CFG.LOGGER.warning(f"Attachment store failed: {failure}")
        return JSONResponse(
            content={"error": "Could not store attachment"}, status_code=507
        )
    display_name = os.path.basename(filename)[:255] or "attachment"
    return JSONResponse(content={"path": path, "name": display_name})


async def _handle_post_chat_message(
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
    is_json = isinstance(message, dict)

    CFG.LOGGER.info(
        f"POST message: is_approval_action={is_approval_action}, "
        f"is_json={is_json}, message={str(message)[:100]}"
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
    CFG.LOGGER.info(f"Sending to input queue: {message[:100]}")
    attachment_paths = attachments if is_string_list(attachments) else []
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
    is_waiting_edit = session_manager.is_waiting_for_edit(session_id)

    if is_json and is_waiting_edit:
        approval_result = session_manager.handle_approval_response(
            session_id, message, is_json=True, tool_call_id=tool_call_id
        )
        if approval_result.get("handled"):
            return JSONResponse(
                content={
                    "status": "approval_handled",
                    "type": approval_result.get("type"),
                }
            )
    elif not is_json:
        approval_result = session_manager.handle_approval_response(
            session_id, message, is_json=False, tool_call_id=tool_call_id
        )
        if approval_result.get("handled"):
            return JSONResponse(
                content={
                    "status": "approval_handled",
                    "type": approval_result.get("type"),
                }
            )
    # A dict never retries as is_json=False: handle_response would deny
    # the pending approval.
    # Re-read: an unhandled claim above may have cleared a stale edit slot.
    is_waiting_edit = session_manager.is_waiting_for_edit(session_id)
    if is_waiting_edit:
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


async def _handle_get_pending_approval(
    session_manager: ChatSessionManager,
    session_id: str,
) -> "JSONResponse":
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    pending = session_manager.get_pending_approvals(session_id)
    is_waiting_edit = session_manager.is_waiting_for_edit(session_id)
    editing_args = (
        session_manager.get_editing_args(session_id) if is_waiting_edit else None
    )
    result = {
        "pending_approvals": pending,
        "is_waiting_for_edit": is_waiting_edit,
        "editing_args": editing_args,
    }
    CFG.LOGGER.info(
        f"GET /approval: is_waiting_edit={is_waiting_edit}, "
        f"editing_args={editing_args}"
    )
    return JSONResponse(content=result)


async def _handle_stream_chat(
    session_manager: ChatSessionManager,
    root_group: AnyGroup,
    session_id: str,
) -> "SSEStreamResponse":
    session = session_manager.get_session(session_id)
    if session is None:
        session = await session_manager.create_session(session_id=session_id)

    if session.task_coroutine is None or session.task_coroutine.done():
        llm_chat, not_found_msg = await resolve_llm_chat_task_for_session(
            session_id, root_group
        )
        if llm_chat is None:
            await session_manager.broadcast(session_id, not_found_msg)
        else:
            approval_channel = HTTPChatApprovalChannel(
                session_manager=session_manager,
                session_id=session_id,
            )
            session.approval_channel = approval_channel
            session.task_coroutine = asyncio.create_task(
                run_chat_session(session, llm_chat, session_manager)
            )

    return SSEStreamResponse(
        session_id=session_id,
        session_manager=session_manager,
    )


async def _handle_get_session_status(
    session_manager: ChatSessionManager,
    session_id: str,
) -> "JSONResponse":
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    session = session_manager.get_session(session_id)
    if session is None:
        return JSONResponse(content={"exists": False})
    return JSONResponse(
        content={
            "exists": True,
            "is_processing": session.is_processing,
            "has_pending_approvals": session_manager.has_pending_approvals(session_id),
        }
    )
