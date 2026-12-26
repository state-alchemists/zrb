"""HTTP-backed UI for the chat session runner: output goes to SSE subscribers,
confirmations through the per-session `HTTPChatApprovalChannel`."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from zrb.llm.capabilities.approval.any_approval_channel import ApprovalContext
from zrb.llm.contracts.shared.input_source import InputProvenance
from zrb.llm.presentation.ui import EventDrivenUI, UIConfig
from zrb.runner.chat.chat_session_manager import ChatSessionManager
from zrb.runner.chat.http_chat import HTTPChatApprovalChannel
from zrb.util.cli.style import remove_style

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic_ai import ToolApproved, ToolDenied
    from pydantic_ai.messages import ToolCallPart

    from zrb.llm.presentation.ui.any_ui import AnyUI


def create_http_ui_factory(
    session_manager: ChatSessionManager,
    session_id: str,
    session_name: str,
    approval_channel: HTTPChatApprovalChannel,
) -> "Callable[..., AnyUI]":
    """Build a UI factory closed over per-session HTTP collaborators."""

    def http_ui_factory(
        ctx,
        llm_task,
        history_manager,
        ui_commands,
        initial_message,
        initial_conversation_name,
        initial_yolo,
        initial_attachments,
        custom_commands=None,
    ):
        cfg = UIConfig.default()
        if ui_commands:
            cfg = cfg.merge_commands(ui_commands)
        cfg.is_yolo = initial_yolo
        cfg.conversation_session_name = session_name

        ui = _HTTPUI(
            session_manager=session_manager,
            session_id=session_id,
            approval_channel=approval_channel,
            ctx=ctx,
            llm_task=llm_task,
            history_manager=history_manager,
            ui_config=cfg,
            initial_message=initial_message,
            initial_attachments=initial_attachments,
        )
        # The route answers a blocked `ask_user` through the session's UI; it
        # is unbound by the runner when the message ends.
        session = session_manager.get_session(session_id)
        if session is not None:
            session.chat_ui = ui
        return ui

    return http_ui_factory


class _HTTPUI(EventDrivenUI):
    # Server shutdown must see the cancellation.
    propagates_cancellation = True

    def __init__(
        self,
        session_manager: ChatSessionManager,
        session_id: str,
        approval_channel: HTTPChatApprovalChannel,
        **kwargs,
    ):
        self._session_manager = session_manager
        self._session_id = session_id
        self._approval_channel = approval_channel
        super().__init__(**kwargs)
        self._input_queue: asyncio.Queue[str] = asyncio.Queue()

    async def print(self, text: str, kind: str = "text") -> None:
        clean = remove_style(text)
        if clean.strip():
            await self._session_manager.broadcast(self._session_id, clean, kind=kind)

    def record_tool_call_block(self, collapsed: str, full: str) -> None:
        """Send a tool row with its full form, for the page to expand on click.

        Scheduled the way `append_to_output` schedules a print, so the row keeps
        its place among the lines around it.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.append_to_output(collapsed, end="", kind="tool_call")
            return
        task = loop.create_task(self._broadcast_tool_block(collapsed, full))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _broadcast_tool_block(self, collapsed: str, full: str) -> None:
        clean_collapsed = remove_style(collapsed)
        if not clean_collapsed.strip():
            return
        clean_full = remove_style(full)
        await self._session_manager.broadcast(
            self._session_id,
            clean_collapsed,
            kind="tool_call",
            detail=clean_full if clean_full != clean_collapsed else None,
        )

    def append_markdown(self, markdown_text: str) -> None:
        """Send raw markdown for the browser to render, skipping the CLI renderer."""
        self.append_to_output(markdown_text, kind="markdown")

    def handle_incoming_message(
        self, text: str, source: InputProvenance | None = None
    ) -> None:
        """Queue an ask-user answer; user turns use the session queue."""
        del source
        self._input_queue.put_nowait(text)

    async def get_input(self, prompt: str) -> str:
        if prompt:
            clean_prompt = remove_style(prompt).strip()
            if clean_prompt:
                await self._session_manager.broadcast(
                    self._session_id, f"❓ {clean_prompt}"
                )
        self.waiting_for_input = True
        try:
            return await self._input_queue.get()
        finally:
            self.waiting_for_input = False

    async def confirm_tool_execution(
        self, call: "ToolCallPart"
    ) -> "ToolApproved | ToolDenied | None":
        context = ApprovalContext(
            tool_name=call.tool_name,
            tool_args=call.args if isinstance(call.args, dict) else {},
            tool_call_id=call.tool_call_id,
        )
        result = await self._approval_channel.request_approval(context)
        return result.to_pydantic_result()

    async def start_event_loop(self) -> None:
        pass

    async def _run_loop(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
    ) -> None:
        """Process one message then return; multi-turn handled by session runner."""
        await self.message_queue.join()
