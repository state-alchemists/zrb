"""Streaming repaints are bounded, not one per chunk.

Every chunk invalidates the screen and every repaint lays the whole screen out
again: unthrottled, a stream of 33 chunks a second kept 86 % of a core busy and
wrote a steady flood to the terminal — which tmux then re-composites for every
other pane in the window. The floor is `LLM_UI_MIN_REDRAW_INTERVAL`.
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


def test_the_application_is_built_with_the_floor():
    """prompt-toolkit's own throttle covers keystrokes and mouse events too."""
    from zrb.llm.presentation.ui.default.app.application import (
        create_prompt_application,
    )

    capture = MagicMock()
    with (
        _with_interval(70),
        patch("prompt_toolkit.Application") as application,
        patch("prompt_toolkit.output.create_output"),
    ):
        create_prompt_application(
            layout=MagicMock(),
            keybindings=MagicMock(),
            style=MagicMock(),
            capture=capture,
        )
    assert application.call_args.kwargs["min_redraw_interval"] == 0.07


@pytest.mark.asyncio
async def test_chunks_inside_one_interval_share_one_repaint():
    repaints = []
    ui = SimpleNamespace(
        pending_invalidate=False,
        invalidate_task=None,
        display=SimpleNamespace(invalidate_ui=lambda: repaints.append(1)),
    )
    output = output_module.UIOutput(ui)
    with patch.object(output_module, "redraw_floor_seconds", return_value=0.05):
        # No await between the calls: a coarse timer (Windows ticks at about
        # 15 ms) must not stretch the burst past the interval under test.
        for _ in range(20):
            output.schedule_invalidate()
        assert repaints == []
        await asyncio.sleep(0.1)
    assert len(repaints) == 1
