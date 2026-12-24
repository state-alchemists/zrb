"""Volume argument parsing and status replies for `/volume`."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.presentation.speech.player import Speaker

VOLUME_STEP_PERCENT = 10


def parse_volume_delta(argument: str) -> int | None:
    """Return percentage points requested by ``+``/``-`` runs, or ``None``."""
    if not argument:
        return None
    sign = argument[0]
    if sign not in "+-" or argument != sign * len(argument):
        return None
    step = VOLUME_STEP_PERCENT * len(argument)
    return step if sign == "+" else -step


def parse_volume_level(argument: str) -> int | None:
    """Return an explicit percentage level (e.g. ``15`` or ``15%``), or ``None``."""
    text = argument.strip().removesuffix("%").strip()
    if not text.isdecimal():
        return None
    return int(text)


def format_volume_reply(speaker: "Speaker") -> str:
    """Format the current volume report for *speaker*."""
    if speaker.is_playing_in_process:
        return f"🔊 Volume {speaker.volume}%"
    return f"🔊 Volume {speaker.volume}% (a player program keeps its own volume)"


def apply_volume_argument(speaker: "Speaker", argument: str) -> str:
    """Apply a `/volume` *argument* (a level, a run of ``+``/``-``, or nothing)
    to *speaker* and report the result."""
    level = parse_volume_level(argument)
    delta = parse_volume_delta(argument)
    if argument and level is None and delta is None:
        return (
            "  Give a level as a number (`15` for fifteen percent), or a run "
            "of + or -: `+++` raises three steps, `--` lowers two"
        )
    if level is not None:
        speaker.set_volume(level)
    elif delta is not None:
        speaker.set_volume(speaker.volume + delta)
    return format_volume_reply(speaker)
