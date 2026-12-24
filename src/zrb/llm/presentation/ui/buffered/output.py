"""Batching a UI's output, so a rate-limited channel is not flooded.

`BufferedOutputMixin` collects what a UI prints, drops spinner and
tool-parameter noise, and hands the rest on whole to `send_buffered` on a timer
and when the buffer fills. What the channel does with the text is the backend's;
this only decides when it goes.
"""

import asyncio
import re

from zrb.config.config import CFG

_PROGRESS_CHARS = "⠇⠏⠋⠙⠹⠸⠼⠴⠦⠧⠇⠁⠂⠃"
_PURE_SPINNER = re.compile(r"^\r[" + _PROGRESS_CHARS + r"\s]*$")
_TRAILING_SPINNER = re.compile(r"[" + _PROGRESS_CHARS + r"]+\s*$")


class BufferedOutputMixin:
    """Mixin for UIs that need to batch output.

    Use this when:
    - Your backend has rate limits (Telegram: ~30 messages/sec)
    - Streaming tokens would create too many API calls
    - You want cleaner message bundling

    Usage:
        class TelegramUI(EventDrivenUI, BufferedOutputMixin):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                BufferedOutputMixin.__init__(self)

            async def send_buffered(self, text: str):
                await self.bot.send_message(self.chat_id, text)

    The print(text, kind) method will buffer output and flush periodically.
    Subclasses can use ``kind`` to decide whether to buffer or send immediately
    (e.g. send ``kind="progress"`` immediately without buffering).
    """

    def __init__(
        self,
        flush_interval: float | None = None,
        max_buffer_size: int | None = None,
    ):
        self._buffer: list[str] = []
        self._flush_interval = (
            flush_interval
            if flush_interval is not None
            else CFG.LLM_UI_FLUSH_INTERVAL / 1000
        )
        self._max_buffer_size = (
            max_buffer_size
            if max_buffer_size is not None
            else CFG.LLM_UI_MAX_BUFFER_SIZE
        )
        self._flush_task: asyncio.Task | None = None
        self._flush_lock = asyncio.Lock()
        # asyncio holds tasks weakly; keep fire-and-forget flushes alive.
        self._pending_flushes: set[asyncio.Task] = set()

    @property
    def buffer(self) -> list[str]:
        """A copy of the buffer's chunks; mutating it leaves the buffer alone."""
        return list(self._buffer)

    @property
    def flush_interval(self) -> float:
        """Get the flush interval in seconds."""
        return self._flush_interval

    @property
    def has_flush_task(self) -> bool:
        """Check if a flush task is currently running."""
        return self._flush_task is not None

    async def start_flush_loop(self):
        """Start (or restart) the periodic flush task. Call this in run_async()."""
        if self._flush_task is not None:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass
        self._flush_task = asyncio.create_task(self._flush_loop())

    async def stop_flush_loop(self):
        """Stop the flush task and do final flush. Call this on exit."""
        if self._flush_task:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass
            self._flush_task = None
        await self._flush_buffer()

    def buffer_output(self, text: str):
        """Add text to buffer, dropping spinner/progress noise. Flushes when full."""
        cleaned = _strip_progress_noise(text)
        if cleaned is None:
            return
        self._buffer.append(cleaned)
        if self._is_buffer_full() and not self._has_running_flush():
            task = asyncio.create_task(self._flush_buffer())
            self._pending_flushes.add(task)
            task.add_done_callback(self._pending_flushes.discard)

    async def send_buffered(self, text: str):
        """Override this to send buffered content."""
        raise NotImplementedError("BufferedOutputMixin requires send_buffered()")

    def _is_buffer_full(self) -> bool:
        return sum(len(chunk) for chunk in self._buffer) > self._max_buffer_size

    def _has_running_flush(self) -> bool:
        return any(not pending.done() for pending in self._pending_flushes)

    async def _flush_buffer(self):
        """Send buffered content to user."""
        if not self._buffer:
            return

        async with self._flush_lock:
            while self._buffer:
                content = "".join(self._buffer).strip()
                self._buffer = []

                if content:
                    await self.send_buffered(content)

    async def _flush_loop(self):
        """Periodically flush buffer."""
        while True:
            await asyncio.sleep(self._flush_interval)
            if self._buffer:
                try:
                    await self._flush_buffer()
                except Exception as e:
                    CFG.LOGGER.debug(f"Periodic UI flush failed: {e}")


def _strip_progress_noise(text: str) -> str | None:
    """*text* without spinner glyphs, or None when nothing worth sending is left."""
    if _PURE_SPINNER.match(text):
        return None
    text = text.replace("\r", "")
    if any(c in text for c in _PROGRESS_CHARS):
        text = _TRAILING_SPINNER.sub("", text).rstrip()
    if not text.strip() or "Prepare tool parameters" in text:
        return None
    return text
