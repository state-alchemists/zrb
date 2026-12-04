"""The answer's two moments: written to the buffer, then painted on the screen."""

import logging

from zrb.llm.presentation.ui.base.paint_timing import PaintTiming


class FakeClock:
    """A clock a test moves by hand, so "later" needs no sleep."""

    def __init__(self) -> None:
        self._now = 0.0

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


def test_the_paint_reports_how_long_the_answer_waited(caplog):
    clock = FakeClock()
    timing = PaintTiming(clock=clock)

    with caplog.at_level(logging.DEBUG):
        timing.note_answer_appended(2153)
        clock.advance(3.5)
        timing.note_screen_painted()

    assert "Answer appended: 2153 characters" in caplog.text
    assert "Answer painted: 3.500s after the append" in caplog.text


def test_only_the_first_paint_after_an_append_is_reported(caplog):
    clock = FakeClock()
    timing = PaintTiming(clock=clock)

    with caplog.at_level(logging.DEBUG):
        timing.note_screen_painted()
        timing.note_answer_appended(10)
        timing.note_screen_painted()
        timing.note_screen_painted()

    assert caplog.text.count("Answer painted") == 1


def test_a_screen_that_stopped_painting_is_reported(caplog):
    clock = FakeClock()
    timing = PaintTiming(clock=clock, stall_seconds=2.0)

    with caplog.at_level(logging.DEBUG):
        timing.note_screen_painted()
        clock.advance(210.4)
        timing.note_screen_painted()

    assert "The screen went 210.4s without painting" in caplog.text


def test_a_gap_below_the_stall_threshold_is_quiet(caplog):
    clock = FakeClock()
    timing = PaintTiming(clock=clock, stall_seconds=2.0)

    with caplog.at_level(logging.DEBUG):
        timing.note_screen_painted()
        clock.advance(1.9)
        timing.note_screen_painted()

    assert "without painting" not in caplog.text
