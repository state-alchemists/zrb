"""Streaming repaints are bounded, not one per chunk.

Every chunk invalidates the screen and every repaint lays the whole screen out
again: unthrottled, a stream of 33 chunks a second kept 86 % of a core busy and
wrote a steady flood to the terminal — which tmux then re-composites for every
other pane in the window. The floor is `LLM_UI_MIN_REDRAW_INTERVAL`. It paces
the transcript's own repaint and nothing else, so no setting can delay typing.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from zrb.llm.presentation.ui.default import output as output_module
from zrb.llm.presentation.ui.default.app import application as application_module
from zrb.llm.presentation.ui.default.app.layout import create_output_field


def _with_interval(ms: int):
    return patch.object(
        application_module,
        "CFG",
        SimpleNamespace(
            LLM_UI_MIN_REDRAW_INTERVAL=ms,
            LLM_UI_MOUSE_SUPPORT_ENABLED=True,
            LLM_UI_SYNCHRONIZED_OUTPUT_ENABLED=True,
        ),
    )


def test_the_floor_is_the_configured_interval_in_seconds():
    with _with_interval(80):
        assert application_module.redraw_floor_seconds() == 0.08


@pytest.mark.parametrize("ms", [0, -5])
def test_no_floor_when_the_interval_is_zero_or_negative(ms):
    with _with_interval(ms):
        assert application_module.redraw_floor_seconds() == 0


def test_the_application_itself_is_not_throttled():
    """prompt-toolkit's own floor would delay a keystroke's echo as well, so a
    large setting would freeze the whole TUI rather than quiet the stream."""
    from zrb.llm.presentation.ui.default.app.application import (
        create_prompt_application,
    )

    with (
        _with_interval(1000),
        patch("prompt_toolkit.Application") as application,
        patch("prompt_toolkit.output.create_output"),
    ):
        create_prompt_application(
            layout=MagicMock(),
            keybindings=MagicMock(),
            style=MagicMock(),
            capture=MagicMock(),
        )
    assert "min_redraw_interval" not in application.call_args.kwargs


def test_the_transcript_buffer_does_not_repaint_the_screen_by_itself():
    """Its repaints come from `schedule_invalidate`, which coalesces them; if
    the buffer also invalidated, every chunk would repaint ahead of that."""
    output_field = create_output_field("", MagicMock())
    assert list(output_field.control.get_invalidate_events()) == []


def _ui():
    return SimpleNamespace(
        pending_invalidate=False,
        invalidate_task=None,
        display=SimpleNamespace(invalidate_ui=lambda: None),
    )


@pytest.mark.asyncio
async def test_chunks_inside_one_interval_share_one_repaint():
    repaints = []
    ui = _ui()
    ui.display = SimpleNamespace(invalidate_ui=lambda: repaints.append(1))
    output = output_module.UIOutput(ui)
    with patch.object(output_module, "redraw_floor_seconds", return_value=0.05):
        # No await between the calls: a coarse timer (Windows ticks at about
        # 15 ms) must not stretch the burst past the interval under test.
        for _ in range(20):
            output.schedule_invalidate()
        assert repaints == []
        await asyncio.sleep(0.1)
    assert len(repaints) == 1


@pytest.mark.asyncio
async def test_scrolling_the_transcript_still_repaints_at_once():
    """The buffer no longer repaints on its own, so scrolling it leans on
    prompt-toolkit repainting after a handled key or mouse event. Wheel events
    reach the pane through a real application, with the repaint counted."""
    from prompt_toolkit import Application
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.output import DummyOutput

    output_field = create_output_field(
        "\n".join(f"line {i}" for i in range(200)), MagicMock()
    )
    with create_pipe_input() as pipe_input:
        app = Application(
            layout=Layout(output_field),
            input=pipe_input,
            output=DummyOutput(),
            mouse_support=True,
        )
        repaints = []
        real_render = app.renderer.render

        def counting_render(*args, **kwargs):
            repaints.append(1)
            return real_render(*args, **kwargs)

        app.renderer.render = counting_render
        task = asyncio.create_task(app.run_async())
        await asyncio.sleep(0.3)
        before = len(repaints)
        cursor = output_field.buffer.cursor_position
        pipe_input.send_text("\x1b[<64;5;5M")  # wheel up over the pane
        for _ in range(100):  # up to 5 s: slow runners, not a fixed guess
            if len(repaints) > before:
                break
            await asyncio.sleep(0.05)
        assert output_field.buffer.cursor_position != cursor
        assert len(repaints) > before
        app.exit()
        await task
