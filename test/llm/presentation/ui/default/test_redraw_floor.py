"""Streaming repaints are bounded, not one per chunk.

Every chunk invalidates the screen and every repaint lays the whole screen out
again: unthrottled, a stream of 33 chunks a second kept 86 % of a core busy and
wrote a steady flood to the terminal — which tmux then re-composites for every
other pane in the window. The floor is `LLM_UI_MIN_REDRAW_INTERVAL`, and it is
held only while a turn runs: at an idle prompt it would only delay a keystroke.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from zrb.llm.presentation.ui.default import output as output_module
from zrb.llm.presentation.ui.default.app import application as application_module


def _with_interval(ms: int):
    return patch.object(
        application_module, "CFG", SimpleNamespace(LLM_UI_MIN_REDRAW_INTERVAL=ms)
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


def test_a_running_turn_holds_the_floor_and_an_idle_prompt_does_not():
    app = SimpleNamespace(min_redraw_interval=None)
    with _with_interval(1000):
        application_module.hold_redraw_floor(app, turn_running=True)
        assert app.min_redraw_interval == 1.0
        application_module.hold_redraw_floor(app, turn_running=False)
        assert app.min_redraw_interval is None


def _ui(*, thinking: bool, built: bool = True):
    return SimpleNamespace(
        pending_invalidate=False,
        invalidate_task=None,
        is_thinking=thinking,
        is_application_built=built,
        application=SimpleNamespace(min_redraw_interval=None),
        display=SimpleNamespace(invalidate_ui=lambda: None),
    )


@pytest.mark.asyncio
async def test_streamed_output_engages_the_floor_at_once():
    ui = _ui(thinking=True)
    with _with_interval(80):
        output_module.UIOutput(ui).schedule_invalidate()
    assert ui.application.min_redraw_interval == 0.08


@pytest.mark.asyncio
async def test_output_at_an_idle_prompt_leaves_the_floor_off():
    ui = _ui(thinking=False)
    with _with_interval(80):
        output_module.UIOutput(ui).schedule_invalidate()
    assert ui.application.min_redraw_interval is None


@pytest.mark.asyncio
async def test_output_before_the_application_exists_builds_nothing():
    ui = _ui(thinking=True, built=False)
    output_module.UIOutput(ui).schedule_invalidate()
    assert ui.application.min_redraw_interval is None


@pytest.mark.asyncio
async def test_chunks_inside_one_interval_share_one_repaint():
    repaints = []
    ui = _ui(thinking=False)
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
