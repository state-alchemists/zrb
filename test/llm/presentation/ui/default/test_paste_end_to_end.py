"""A pasted block reaches the model as one turn, not one turn per line.

The merge window is pinned on the queue on its own; this runs it under a real
`Application` fed through a pipe, the way a paste arrives, so the wiring that
consumes the queue — and the hold that lets a burst settle — is exercised end
to end.

The window is wall-clock, so the machine decides how far apart two pasted lines
land: a loaded worker outran the 100 ms default, split the burst, and this test
failed under the parallel suite while passing alone. The test owns the clock
here instead, and moves it only when it wants the queue to release.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import Callable
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from prompt_toolkit import Application
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.lexers import SimpleLexer
from prompt_toolkit.output.vt100 import Vt100_Output

from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.presentation.ui.base import message_queue as message_queue_module
from zrb.llm.presentation.ui.base import (
    message_queue_submission as message_queue_submission_module,
)
from zrb.llm.presentation.ui.default.ui import UI


class _FrozenClock:
    """The clock the paste-merge window reads, held still by the test.

    `MessageQueue` reads `datetime.now()` from its own module, so replacing
    that name freezes both the decision to merge and the hold before the pop.
    """

    def __init__(self) -> None:
        self._now = datetime.now()

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


def _create_ui() -> UI:
    llm_task = MagicMock(hook_manager=None, active_hook_manager=None)
    history_manager = MagicMock()
    history_manager.search.return_value = []
    return UI(
        ctx=Context(SharedContext(), "test", 0, ""),
        output_lexer=SimpleLexer(),
        llm_task=llm_task,
        history_manager=history_manager,
    )


def _pending_texts(ui: UI) -> list[str]:
    """What the message loop holds and has not started yet, oldest first."""
    return [entry.text for entry in ui.effective_message_queue.pending()]


async def _wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    """Wait for the application to catch up; a full-screen render is not instant."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("the application never reached the expected state")
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_a_pasted_block_reaches_the_model_as_one_message():
    ui = _create_ui()
    received: list[str] = []
    got_message = asyncio.Event()

    async def fake_stream(llm_task, user_message, attachments=None):
        received.append(user_message)
        got_message.set()

    ui.stream_ai_response = fake_stream
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=40, columns=100))
    clock = _FrozenClock()

    with (
        patch("prompt_toolkit.output.create_output", return_value=output),
        patch.object(message_queue_module, "datetime", clock),
        patch.object(message_queue_submission_module, "datetime", clock),
        create_pipe_input() as terminal,
    ):
        app = Application(
            layout=ui.application.layout,
            key_bindings=ui.application.key_bindings,
            input=terminal,
            output=output,
            full_screen=True,
        )
        loop_task = asyncio.create_task(ui.process_messages_loop())
        app_task = asyncio.create_task(app.run_async())
        try:
            await _wait_until(lambda: app.is_running)

            # One write, the way a terminal sends a paste: three lines, an
            # Enter between each pair and one at the end. The clock is still,
            # so the three lines merge however long the worker takes to read
            # them.
            terminal.send_text("line one\rline two\rline three\r")
            await _wait_until(
                lambda: _pending_texts(ui) == ["line one\nline two\nline three"],
                timeout=10,
            )
            # Let the window pass: the queue releases the block as one message.
            clock.advance(1.0)
            await asyncio.wait_for(got_message.wait(), timeout=5)
            # No second turn starts once the burst has been merged.
            await asyncio.sleep(0.2)
            assert received == ["line one\nline two\nline three"]

            # A line typed after the window is its own message, not a merge
            # with the block before it.
            received.clear()
            got_message.clear()
            clock.advance(1.0)
            terminal.send_text("after the window\r")
            await _wait_until(
                lambda: _pending_texts(ui) == ["after the window"], timeout=10
            )
            clock.advance(1.0)
            await asyncio.wait_for(got_message.wait(), timeout=5)
            assert received == ["after the window"]
        finally:
            loop_task.cancel()
            app.exit()
            await app_task
            try:
                await loop_task
            except asyncio.CancelledError:
                pass
