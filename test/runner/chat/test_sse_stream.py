import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest


class TestSSEStreamResponse:
    @pytest.mark.asyncio
    async def test_initialization(self):
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        mock_session = MagicMock()
        mock_session.output_queue = asyncio.Queue()
        mock_manager = MagicMock()
        mock_manager.get_session.return_value = mock_session

        response = SSEStreamResponse(
            session_id="test-session",
            session_manager=mock_manager,
        )
        assert response.session_id == "test-session"
        assert response.output_queue is not None

    @pytest.mark.asyncio
    async def test_headers(self):
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        mock_session = MagicMock()
        mock_session.output_queue = asyncio.Queue()
        mock_manager = MagicMock()
        mock_manager.get_session.return_value = mock_session

        response = SSEStreamResponse(
            session_id="test-session",
            session_manager=mock_manager,
        )
        assert response.headers["Cache-Control"] == "no-cache"
        assert response.headers["Connection"] == "keep-alive"
        assert response.headers["X-Accel-Buffering"] == "no"
        assert response.media_type == "text/event-stream"

    @pytest.mark.asyncio
    async def test_session_id_assignment(self):
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        mock_session = MagicMock()
        mock_session.output_queue = asyncio.Queue()
        mock_manager = MagicMock()
        mock_manager.get_session.return_value = mock_session

        response = SSEStreamResponse(
            session_id="my-session-id",
            session_manager=mock_manager,
        )
        assert response.session_id == "my-session-id"

    @pytest.mark.asyncio
    async def test_queue_from_session(self):
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        mock_queue = asyncio.Queue()
        mock_session = MagicMock()
        mock_session.output_queue = mock_queue
        mock_manager = MagicMock()
        mock_manager.get_session.return_value = mock_session

        response = SSEStreamResponse(
            session_id="test",
            session_manager=mock_manager,
        )
        assert response.output_queue is mock_queue

    @pytest.mark.asyncio
    async def test_event_generator_connected_event(self):
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        mock_queue = asyncio.Queue()
        mock_session = MagicMock()
        mock_session.output_queue = mock_queue
        mock_manager = MagicMock()
        mock_manager.get_session.return_value = mock_session

        response = SSEStreamResponse(
            session_id="test-session",
            session_manager=mock_manager,
        )

        generator = response.body_iterator
        try:
            first_event = await generator.__anext__()

            assert first_event.startswith("event: connected\n")
            data = json.loads(first_event.split("data: ")[1])
            assert data["status"] == "connected"
            assert data["session_id"] == "test-session"
        finally:
            response.close()
            await generator.aclose()

    @pytest.mark.asyncio
    async def test_event_generator_dict_item(self):
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        mock_queue = asyncio.Queue()
        # Put a dict item in the queue
        await mock_queue.put({"text": "hello", "kind": "user"})
        mock_session = MagicMock()
        mock_session.output_queue = mock_queue
        mock_manager = MagicMock()
        mock_manager.get_session.return_value = mock_session

        response = SSEStreamResponse(
            session_id="test-session",
            session_manager=mock_manager,
        )

        generator = response.body_iterator
        try:
            _ = await generator.__anext__()  # connected event
            data_event = await generator.__anext__()

            # Should contain the text and type
            assert data_event.startswith("data: ")
            data = json.loads(data_event.split("data: ")[1])
            assert data["text"] == "hello"
            assert data["type"] == "user"
        finally:
            response.close()
            await generator.aclose()

    @pytest.mark.asyncio
    async def test_event_generator_string_item(self):
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        mock_queue = asyncio.Queue()
        # Put a string item in the queue
        await mock_queue.put("plain text message")
        mock_session = MagicMock()
        mock_session.output_queue = mock_queue
        mock_manager = MagicMock()
        mock_manager.get_session.return_value = mock_session

        response = SSEStreamResponse(
            session_id="test-session",
            session_manager=mock_manager,
        )

        generator = response.body_iterator
        try:
            _ = await generator.__anext__()  # connected event
            data_event = await generator.__anext__()

            assert data_event.startswith("data: ")
            data = json.loads(data_event.split("data: ")[1])
            assert data["text"] == "plain text message"
            assert data["type"] == "text"
        finally:
            response.close()
            await generator.aclose()

    @pytest.mark.asyncio
    async def test_event_generator_timeout_keepalive(self):
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        mock_queue = asyncio.Queue()
        mock_session = MagicMock()
        mock_session.output_queue = mock_queue
        mock_manager = MagicMock()
        mock_manager.get_session.return_value = mock_session

        response = SSEStreamResponse(
            session_id="test-session",
            session_manager=mock_manager,
        )

        generator = response.body_iterator
        try:
            _ = await generator.__anext__()  # connected event

            with patch("asyncio.wait_for") as mock_wait_for:
                mock_wait_for.side_effect = asyncio.TimeoutError
                keepalive_event = await generator.__anext__()
                assert keepalive_event == ": keepalive\n\n"
        finally:
            response.close()
            await generator.aclose()

    @pytest.mark.asyncio
    async def test_event_generator_cancelled_error(self):
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        mock_queue = asyncio.Queue()
        mock_session = MagicMock()
        mock_session.output_queue = mock_queue
        mock_manager = MagicMock()
        mock_manager.get_session.return_value = mock_session

        response = SSEStreamResponse(
            session_id="test-session",
            session_manager=mock_manager,
        )

        generator = response.body_iterator
        try:
            _ = await generator.__anext__()  # connected event

            with patch("asyncio.wait_for") as mock_wait_for:
                mock_wait_for.side_effect = asyncio.CancelledError
                # CancelledError should cause StopAsyncIteration
                with pytest.raises(StopAsyncIteration):
                    await generator.__anext__()
        finally:
            response.close()
            await generator.aclose()


class TestSSEStreamTracksReaders:
    @pytest.mark.asyncio
    async def test_a_stream_counts_as_a_reader_until_it_closes(self):
        from zrb.runner.chat.chat_session_manager import ChatSession
        from zrb.runner.chat.sse_stream import SSEStreamResponse

        session = ChatSession(session_id="s", session_name="s")
        manager = MagicMock()
        manager.get_session.return_value = session
        response = SSEStreamResponse(session_id="s", session_manager=manager)
        generator = response.body_iterator

        await generator.__anext__()
        assert session.active_streams == 1

        response.close()
        await generator.aclose()
        assert session.active_streams == 0


def test_a_tool_row_event_carries_its_full_form():
    from zrb.runner.chat.sse_stream import _format_event

    event = json.loads(
        _format_event({"text": "short", "kind": "tool_call", "detail": "long"})[6:]
    )
    assert event == {"type": "tool_call", "text": "short", "detail": "long"}
    plain = json.loads(_format_event({"text": "hi", "kind": "text"})[6:])
    assert "detail" not in plain
