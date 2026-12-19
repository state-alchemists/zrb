"""The server-sent-events response a session streams through, with a keepalive while it is idle.

One event per item on the session's output queue, carrying the text and its
kind. Putting an item there is `ChatSessionManager.broadcast`'s.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

# Eager: FastAPI must resolve this route return annotation to a Response
# subclass to skip building a pydantic response model.
from fastapi.responses import StreamingResponse

from zrb.config.config import CFG

if TYPE_CHECKING:
    from zrb.runner.chat.chat_session_manager import ChatSessionManager


class SSEStreamResponse(StreamingResponse):
    def __init__(  # noqa: C901 -- closure-inflated factory; radon score <= 4
        self,
        session_id: str,
        session_manager: ChatSessionManager,
        **kwargs,
    ):
        session = session_manager.get_session(session_id)
        # The route creates the session before it builds this response.
        if session is None:
            raise RuntimeError(
                f"no chat session named {session_id!r}; the route is expected to "
                "create it before it builds this response"
            )
        self.session_id = session_id
        self.output_queue = session.output_queue
        self._closed = False

        async def event_generator():
            # A session with a reader is in use; the idle sweep leaves it be.
            session.active_streams += 1
            try:
                yield f"event: connected\ndata: {json.dumps({'status': 'connected', 'session_id': session_id})}\n\n"

                while True:
                    if self._closed:
                        break
                    try:
                        get_task = asyncio.create_task(self.output_queue.get())
                        try:
                            item = await asyncio.wait_for(
                                get_task, timeout=CFG.LLM_SSE_KEEPALIVE_TIMEOUT / 1000
                            )
                        except asyncio.TimeoutError:
                            yield ": keepalive\n\n"
                            continue
                        except asyncio.CancelledError:
                            get_task.cancel()
                            try:
                                await get_task
                            except asyncio.CancelledError:
                                pass
                            raise

                        if isinstance(item, dict):
                            text = item.get("text", "")
                            kind = item.get("kind", "text")
                        else:
                            text = item
                            kind = "text"
                        yield f"data: {json.dumps({'type': kind, 'text': text}, ensure_ascii=False)}\n\n"
                    except asyncio.CancelledError:
                        break
            finally:
                session.active_streams -= 1
                session.touch()

        super().__init__(
            content=event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    def close(self):
        """Mark the stream as closed to stop the generator loop."""
        self._closed = True
