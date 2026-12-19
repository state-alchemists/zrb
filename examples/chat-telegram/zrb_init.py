"""
Telegram + CLI Chat - Dual Mode Example

This example provides CLI + Telegram dual mode chat.
Both Telegram and terminal receive all messages and can respond.

Setup:
1. Create Telegram bot via @BotFather
2. Get your chat ID
3. Set environment variables:
   export TELEGRAM_BOT_TOKEN="your-bot-token"
   export TELEGRAM_CHAT_ID="your-chat-id"

Usage:
    cd examples/chat-telegram
    zrb llm chat "Hello!"

Features:
- Dual Output: LLM responses appear in BOTH Telegram and terminal
- Dual Input: Reply from EITHER Telegram or terminal
- Attachments: send a photo or document from Telegram to attach it to the turn
- Multiplexed Approvals: Approve/deny from either channel (first response wins)
- Shared History: One conversation, synced across channels
"""

from __future__ import annotations

import asyncio
import html
import json
import os

try:
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    from telegram.ext import (
        Application,
        CallbackQueryHandler,
        MessageHandler,
        filters,
    )

    _HAS_TELEGRAM = True
except ImportError:
    _HAS_TELEGRAM = False

from zrb.builtin.llm.chat import llm_chat
from zrb.llm.capabilities.approval import (
    AnyApprovalChannel,
    ApprovalContext,
    ApprovalResult,
)
from zrb.llm.contracts.shared.input_source import InputProvenance
from zrb.llm.presentation.ui import BufferedOutputMixin, EventDrivenUI
from zrb.util.cli.style import remove_style

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TELEGRAM_INPUT = InputProvenance("Telegram")

# Which print() kinds never reach Telegram. "streaming" is skipped because
# the full answer already arrives once as "text" after the run finishes —
# forwarding each token too just duplicates it. Extend/subclass TelegramUI
# and pass a different skip_kinds= to change what's rendered.
SKIP_KINDS = frozenset({"progress", "streaming", "thinking", "tool_call", "usage"})


class TelegramBot:
    """Telegram bot wrapper for sending messages."""

    _instance = None

    def __init__(self, token: str):
        self.token = token
        self._app: Application | None = None

    @classmethod
    def get(cls, token: str | None = None) -> "TelegramBot":
        resolved = token or BOT_TOKEN
        if cls._instance is None:
            cls._instance = cls(resolved)
        elif cls._instance.token != resolved:
            raise ValueError(
                "TelegramBot singleton already created with a different token. "
                "Restart the process to use a new token."
            )
        return cls._instance

    async def start(self):
        self._app = Application.builder().token(self.token).build()
        await self._app.initialize()
        await self._app.start()
        if self._app.updater:
            await self._app.updater.start_polling()
        return self._app

    async def send(self, chat_id: str, text: str, raw: bool = False, **kwargs):
        if not self._app:
            return
        if raw:
            clean = text.strip()
        else:
            from zrb.util.cli.style import remove_style

            clean = remove_style(text).strip()
        if not clean:
            return
        for chunk in _split(clean, 4000):
            await self._app.bot.send_message(chat_id=chat_id, text=chunk, **kwargs)

    def add_handler(self, handler):
        if self._app:
            self._app.add_handler(handler)


def _split(text: str, max_len: int) -> list[str]:
    if len(text) <= max_len:
        return [text]
    return [text[i : i + max_len] for i in range(0, len(text), max_len)]


class TelegramUI(EventDrivenUI, BufferedOutputMixin):
    """Telegram UI using EventDrivenUI with buffered output."""

    # Kinds seen from the LLM run loop: text, streaming, thinking, tool_call,
    # usage, progress, todo_progress, message, agent, exec, prompt.
    # Skipped by default; pass skip_kinds= to change what reaches Telegram.
    DEFAULT_SKIP_KINDS = frozenset({"progress", "streaming"})

    def __init__(
        self,
        bot: TelegramBot,
        chat_id: str,
        skip_kinds: frozenset[str] | None = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        BufferedOutputMixin.__init__(self, flush_interval=2.0, max_buffer_size=3000)
        self.bot = bot
        self.chat_id = chat_id
        self.skip_kinds = (
            skip_kinds if skip_kinds is not None else self.DEFAULT_SKIP_KINDS
        )
        self._approval_channel: TelegramApproval | None = None
        self._stop_event = asyncio.Event()
        self._message_handler_registered = False

    def set_approval_channel(self, approval: "TelegramApproval"):
        """Set the approval channel for edit routing."""
        self._approval_channel = approval

    async def send_buffered(self, text: str) -> None:
        # Send pre-formatted HTML content directly (no ANSI stripping needed)
        await self.bot.send(self.chat_id, text, raw=True, parse_mode="HTML")

    async def print(self, text: str, kind: str = "text") -> None:
        if kind in self.skip_kinds:
            return
        clean = remove_style(text)
        if "Streaming response" in clean:
            return  # status placeholder, not real content
        escaped = html.escape(clean)
        # Final response always arrives as kind="text" — keep that plain;
        # anything else that made it past skip_kinds is secondary, italicize it.
        self.buffer_output(escaped if kind == "text" else f"<i>{escaped}</i>")

    async def start_event_loop(self) -> None:
        if not self.bot._app:
            await self.bot.start()

        await self.start_flush_loop()

        async def handle_message(update, _context):
            if str(update.message.chat_id) != self.chat_id:
                return
            text = update.message.text
            # Check if approval channel is waiting for edit input
            if (
                self._approval_channel
                and self._approval_channel._waiting_for_edit_tool_call_id
            ):
                self._approval_channel.handle_text_input(text)
            else:
                self.handle_incoming_message(text, TELEGRAM_INPUT)

        async def handle_photo(update, _context):
            if str(update.message.chat_id) != self.chat_id:
                return
            # Telegram compresses photos into JPEG regardless of the
            # original format; [-1] is the highest-resolution size offered.
            photo = update.message.photo[-1]
            if await self._download_and_queue_attachment(
                photo, "photo.jpg", "image/jpeg"
            ):
                self.handle_incoming_message(
                    update.message.caption or "", TELEGRAM_INPUT
                )

        async def handle_document(update, _context):
            if str(update.message.chat_id) != self.chat_id:
                return
            # lazy: zrb internal (heavy via transitive — pdf/image_scale imports)
            from zrb.llm.contracts.util.attachment import get_media_type

            document = update.message.document
            filename = document.file_name or "file"
            media_type = get_media_type(filename)
            if not media_type:
                await self.bot.send(
                    self.chat_id, f"❌ Unsupported file type: {filename}"
                )
                return
            if await self._download_and_queue_attachment(
                document, filename, media_type
            ):
                self.handle_incoming_message(
                    update.message.caption or "", TELEGRAM_INPUT
                )

        if not self._message_handler_registered:
            self.bot.add_handler(MessageHandler(filters.TEXT, handle_message))
            self.bot.add_handler(MessageHandler(filters.PHOTO, handle_photo))
            self.bot.add_handler(MessageHandler(filters.Document.ALL, handle_document))
            self._message_handler_registered = True

        await self._stop_event.wait()

    async def _download_and_queue_attachment(
        self, tg_file_source, filename: str, media_type: str
    ) -> bool:
        """Download a Telegram photo/document and queue it as a pending attachment.

        Applies the same size cap and magic-byte check as the CLI's `/attach`
        and the web chat's upload endpoint, so a spoofed or oversized file
        can't reach the model through this third entry point either. Returns
        True on success, False if the attachment was rejected (a message
        explaining why has already been sent to the chat).
        """
        # lazy: zrb internal (heavy via transitive — pdf/image_scale imports)
        from zrb.config.config import CFG
        from zrb.llm.contracts.util.attachment import check_attachment_bytes

        limit = CFG.LLM_MAX_ATTACHMENT_BYTES
        declared_size = getattr(tg_file_source, "file_size", None)
        if declared_size and limit > 0 and declared_size > limit:
            await self.bot.send(
                self.chat_id,
                f"❌ {filename} too large "
                f"({declared_size} bytes, limit {limit} bytes)",
            )
            return False
        tg_file = await tg_file_source.get_file()
        data = bytes(await tg_file.download_as_bytearray())
        rejection = check_attachment_bytes(data, media_type)
        if rejection:
            await self.bot.send(self.chat_id, f"❌ {filename} {rejection}")
            return False
        # lazy: pydantic_ai is heavy; only needed when an attachment arrives
        from pydantic_ai import BinaryContent

        self._pending_attachments.append(
            BinaryContent(data=data, media_type=media_type)
        )
        return True

    def stop_event_loop(self) -> None:
        """Signal the event loop to exit cleanly."""
        self._stop_event.set()


class TelegramApproval(AnyApprovalChannel):
    """Telegram approval channel with inline keyboard buttons."""

    _instances: dict[str, "TelegramApproval"] = {}
    _callback_handler_registered: bool = False

    def __init__(self, bot: TelegramBot, chat_id: str):
        self.bot = bot
        self.chat_id = chat_id
        self._pending: dict[str, asyncio.Future] = {}
        self._pending_context: dict[str, ApprovalContext] = {}
        self._waiting_for_edit_tool_call_id: str | None = None

    async def request_approval(self, context: ApprovalContext) -> ApprovalResult:
        await self._ensure_handler()

        import json

        args = html.escape(json.dumps(context.tool_args, indent=2, default=str)[:3000])
        text = (
            f"🔔 Tool: <code>{html.escape(context.tool_name)}</code>\n<pre>{args}</pre>"
        )

        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "✅ Approve", callback_data=f"yes:{context.tool_call_id}"
                    ),
                    InlineKeyboardButton(
                        "❌ Deny", callback_data=f"no:{context.tool_call_id}"
                    ),
                ],
                [
                    InlineKeyboardButton(
                        "✏️ Edit Args", callback_data=f"edit:{context.tool_call_id}"
                    ),
                ],
            ]
        )

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self._pending[context.tool_call_id] = future
        self._pending_context[context.tool_call_id] = context

        await self.bot.send(
            self.chat_id,
            text,
            raw=True,
            reply_markup=keyboard,
            parse_mode="HTML",
        )

        try:
            return await future
        except asyncio.CancelledError:
            self._pending.pop(context.tool_call_id, None)
            self._pending_context.pop(context.tool_call_id, None)
            raise

    async def notify(
        self, message: str, context: ApprovalContext | None = None
    ) -> None:
        await self.bot.send(self.chat_id, message)

    async def _ensure_handler(self):
        TelegramApproval._instances[self.chat_id] = self
        if TelegramApproval._callback_handler_registered:
            return
        TelegramApproval._callback_handler_registered = True

        async def handle_callback(update, context):
            query = update.callback_query
            await query.answer()
            action, tool_call_id = query.data.split(":", 1)

            chat_id = str(query.message.chat_id)
            if chat_id not in TelegramApproval._instances:
                return

            instance = TelegramApproval._instances[chat_id]

            if action == "yes":
                if tool_call_id in instance._pending:
                    future = instance._pending.pop(tool_call_id)
                    instance._pending_context.pop(tool_call_id, None)
                    future.set_result(ApprovalResult(approved=True))
                await query.edit_message_text("✅ Approved")

            elif action == "no":
                if tool_call_id in instance._pending:
                    future = instance._pending.pop(tool_call_id)
                    instance._pending_context.pop(tool_call_id, None)
                    future.set_result(
                        ApprovalResult(approved=False, message="User denied")
                    )
                await query.edit_message_text("❌ Denied")

            elif action == "edit":
                if tool_call_id in instance._pending:
                    context_obj = instance._pending_context.get(tool_call_id)
                    args = html.escape(
                        json.dumps(
                            context_obj.tool_args if context_obj else {},
                            indent=2,
                            default=str,
                        )
                    )
                    tool_name = html.escape(
                        context_obj.tool_name if context_obj else "tool"
                    )
                    await instance.bot.send(
                        chat_id,
                        f"✏️ Editing <code>{tool_name}</code>\n\n"
                        f"Send new arguments (JSON or YAML format):\n"
                        f"<pre>{args}</pre>",
                        raw=True,
                        parse_mode="HTML",
                    )
                    # Mark as waiting for edit input
                    instance._waiting_for_edit_tool_call_id = tool_call_id

        self.bot.add_handler(CallbackQueryHandler(handle_callback))

    def handle_text_input(self, text: str):
        """Handle text input when waiting for edit."""
        if self._waiting_for_edit_tool_call_id:
            tool_call_id = self._waiting_for_edit_tool_call_id
            self._waiting_for_edit_tool_call_id = None
            if tool_call_id in self._pending:
                future = self._pending.pop(tool_call_id)
                self._pending_context.pop(tool_call_id, None)
                new_args = self._parse_edited_content(text)
                if new_args is not None:
                    future.set_result(
                        ApprovalResult(approved=True, override_args=new_args)
                    )
                else:
                    future.set_result(
                        ApprovalResult(approved=False, message="Invalid format")
                    )

    def _parse_edited_content(self, content: str) -> dict | None:
        """Parse edited content as JSON or YAML."""
        import yaml

        content = content.strip()
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        try:
            parsed = yaml.safe_load(content)
            if isinstance(parsed, dict):
                return parsed
        except yaml.YAMLError:
            pass
        return None


if not _HAS_TELEGRAM:
    if BOT_TOKEN and CHAT_ID:
        print("❌ Telegram + CLI dual mode requires python-telegram-bot:")
        print('   pip install "python-telegram-bot>=20.0"')
    else:
        print(
            "❌ Telegram + CLI dual mode requires python-telegram-bot "
            "and both environment variables:"
        )
        print('   pip install "python-telegram-bot>=20.0"')
        print('   export TELEGRAM_BOT_TOKEN="your-bot-token"')
        print('   export TELEGRAM_CHAT_ID="your-chat-id"')
        print("\nSee README.md for setup instructions.")
elif BOT_TOKEN and CHAT_ID:
    bot = TelegramBot.get(BOT_TOKEN)
    telegram_approval = TelegramApproval(bot, CHAT_ID)

    # create_ui_factory wires the 8 standard factory kwargs (ctx, llm_task,
    # history_manager, ui_commands, initial_*, ...) to TelegramUI for us, so we
    # only add the per-instance approval-channel wiring on top.
    from zrb.llm.presentation.ui import create_ui_factory

    _telegram_ui_factory = create_ui_factory(
        TelegramUI, bot=bot, chat_id=CHAT_ID, skip_kinds=SKIP_KINDS
    )

    def telegram_ui_factory(*args, **kwargs):
        ui = _telegram_ui_factory(*args, **kwargs)
        ui.set_approval_channel(telegram_approval)
        return ui

    llm_chat.append_ui_factory(telegram_ui_factory)
    llm_chat.append_approval_channel(telegram_approval)

    print(f"🤖 Telegram + CLI dual mode for chat ID: {CHAT_ID}")
    print("   Both channels receive all messages.")
    print("   Approvals work from both - first response wins!")

else:
    print("❌ Telegram + CLI dual mode requires both environment variables:")
    print('   export TELEGRAM_BOT_TOKEN="your-bot-token"')
    print('   export TELEGRAM_CHAT_ID="your-chat-id"')
    print("\nSee README.md for setup instructions.")
