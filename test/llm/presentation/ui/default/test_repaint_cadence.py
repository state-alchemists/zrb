"""The cadence of the default UI's own repaints, and the dots that ride on it."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from zrb.llm.presentation.ui.default import repaint_cadence


def _with_interval(ms: int):
    return patch.object(
        repaint_cadence, "CFG", SimpleNamespace(LLM_UI_ACTIVE_REFRESH_INTERVAL=ms)
    )


def _dots_at(ms: int, now: float) -> str:
    with (
        _with_interval(ms),
        patch.object(repaint_cadence.time, "monotonic", return_value=now),
    ):
        return repaint_cadence.working_dots()


def test_the_active_wait_is_the_configured_interval_in_seconds():
    with _with_interval(750):
        assert repaint_cadence.active_repaint_seconds() == 0.75


@pytest.mark.parametrize("ms", [0, -5, 10])
def test_the_active_wait_has_a_floor_so_a_mistyped_value_cannot_spin(ms):
    with _with_interval(ms):
        assert repaint_cadence.active_repaint_seconds() == 0.1


def test_the_dots_step_once_per_interval_and_wrap_after_three():
    assert [_dots_at(500, 0.5 * i + 0.01) for i in range(5)] == [
        "   ",
        ".  ",
        ".. ",
        "...",
        "   ",
    ]


def test_repainting_twice_within_one_interval_shows_the_same_dots():
    """The old counter moved on every render, so a keystroke changed the bar."""
    assert _dots_at(500, 10.01) == _dots_at(500, 10.4)


def test_the_dots_keep_their_speed_when_the_interval_changes():
    # 2.5 s in: 5 steps at 500 ms (dots=1), 2 steps at 1000 ms (dots=2).
    assert _dots_at(500, 2.51) == ".  "
    assert _dots_at(1000, 2.51) == ".. "
