"""The answer reaches the screen before the run's Stop hooks finish.

The hooks run inside the run, so the caller's append used to wait for all of
them: a finish-nudge judge reading the turn for forty seconds held the answer
off the screen for forty seconds while the voice had already finished. The run
now presents the answer the moment the text exists, through a presenter
`run_turn` binds, and `run_turn` appends nothing for an answer already drawn.

A real `SimpleUI` rather than a stand-in, because the display rule the answer
lands under — `BaseUIDisplay`'s — is what the assertion reads.
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from zrb.llm.contracts.shared.agent_state import current_answer_presenter
from zrb.llm.presentation.ui.simple_ui_base import SimpleUI
from zrb.llm.presentation.ui.turn_execution import run_turn


class _RecordingUI(SimpleUI):
    """A real `BaseUI` that keeps what it wrote instead of drawing a stream."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.written: list[str] = []

    def append_to_output(
        self, *values, sep=" ", end="\n", file=None, flush=False, kind="text"
    ):
        self.written.append(sep.join(str(value) for value in values) + end)

    async def print(self, text: str, kind: str) -> None:
        self.written.append(text)

    async def get_input(self, prompt: str) -> str:
        return ""


def _ui() -> _RecordingUI:
    ui = _RecordingUI(
        ctx=MagicMock(), llm_task=MagicMock(), history_manager=MagicMock()
    )
    # A chosen name, not a generated one, so a finished turn does not start an
    # auto-naming model call inside the test.
    ui.conversation_session_name = "chosen-by-the-user"
    return ui


def _task_that_presents(ui, answer: str, seen: list[str]) -> MagicMock:
    """A task whose run behaves like the engine's: present, then return."""
    task = MagicMock()
    task.set_ui = MagicMock()

    async def async_run(session) -> str:
        presenter = current_answer_presenter.get()
        assert presenter is not None, "run_turn must bind a presenter"
        presenter(answer)
        seen.append(ui.display.last_output)
        return answer

    task.async_run = async_run
    return task


@pytest.mark.asyncio
async def test_the_answer_is_on_screen_before_the_run_returns():
    ui = _ui()
    seen: list[str] = []

    await run_turn(ui, _task_that_presents(ui, "Hello, Go.", seen), "hello")

    assert seen == ["Hello, Go."]


@pytest.mark.asyncio
async def test_an_answer_the_run_drew_is_not_drawn_again():
    ui = _ui()

    await run_turn(ui, _task_that_presents(ui, "Hello, Go.", []), "hello")

    assert "".join(ui.written).count("Hello, Go.") == 1


@pytest.mark.asyncio
async def test_a_run_that_draws_nothing_still_gets_its_answer_written():
    """A run that returns without presenting — a nested one, or a hook chain
    that never reached the end — must still get its answer on screen, once."""
    ui = _ui()
    task = MagicMock()
    task.set_ui = MagicMock()

    async def async_run(session) -> str:
        return "Hello, Go."

    task.async_run = async_run

    await run_turn(ui, task, "hello")

    assert "".join(ui.written).count("Hello, Go.") == 1


@pytest.mark.asyncio
async def test_the_returned_answer_settles_last_output_after_a_side_effect_round():
    """A non-replacing extension returns the earlier answer, not the last
    acknowledgement that reached the presenter."""
    ui = _ui()
    task = MagicMock()
    task.set_ui = MagicMock()

    async def async_run(session) -> str:
        presenter = current_answer_presenter.get()
        presenter("Original answer")
        presenter("Side-effect acknowledgment")
        return "Original answer"

    task.async_run = async_run

    await run_turn(ui, task, "hello")

    assert ui.display.last_output == "Original answer"


@pytest.mark.asyncio
async def test_a_failed_turn_after_presentation_leaves_no_answer():
    """A displayed round is provisional until the run returns."""
    ui = _ui()
    task = MagicMock()
    task.set_ui = MagicMock()

    async def async_run(session) -> str:
        current_answer_presenter.get()("Partial answer")
        raise RuntimeError("continuation failed")

    task.async_run = async_run

    await run_turn(ui, task, "hello")

    assert ui.display.last_output == ""
    assert ui.last_result_data is None
    # The provisional line stays in an append-only transcript; the failure
    # marker immediately after it is the invalidation.
    written = "".join(ui.written)
    assert written.index("Partial answer") < written.index(
        "[The provisional answer above was not completed.]"
    )


@pytest.mark.asyncio
async def test_a_cancelled_turn_after_presentation_leaves_no_answer():
    ui = _ui()
    task = MagicMock()
    task.set_ui = MagicMock()

    async def async_run(session) -> str:
        current_answer_presenter.get()("Rejected answer")
        raise asyncio.CancelledError()

    task.async_run = async_run

    with pytest.raises(asyncio.CancelledError):
        await run_turn(ui, task, "hello")

    assert ui.display.last_output == ""
    assert ui.last_result_data is None
    written = "".join(ui.written)
    assert written.index("Rejected answer") < written.index(
        "[The provisional answer above was not completed.]"
    )


@pytest.mark.asyncio
async def test_a_post_processed_answer_is_not_drawn_twice():
    """The presenter records what it drew; the run returns the processed text,
    so the two need not compare equal."""
    ui = _ui()
    task = MagicMock()
    task.set_ui = MagicMock()

    async def async_run(session) -> str:
        current_answer_presenter.get()("\x1b[31mHello\x1b[0m, Go.")
        return "Hello, Go."

    task.async_run = async_run

    await run_turn(ui, task, "hello")

    assert "".join(ui.written).count("Hello") == 1
    assert ui.display.last_output == "Hello, Go."
