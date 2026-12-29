"""Line shaping for the rendered block: folding, cutting, counting, sectioning.

Everything here works on text alone, so a caller can measure a document before
anything is written or injected.
"""

from __future__ import annotations

from collections.abc import Sequence

from zrb.llm.contracts.memory.model import injection_reason


def normalize_one_line(value: str) -> str:
    """Collapse internal whitespace in *value* into single spaces."""
    return " ".join(value.split())


def is_injectable_memory_text(text: str) -> bool:
    """Whether *text* may be emitted into an injected memory block."""
    return injection_reason(normalize_one_line(text)) is None


def cut_lines(text: str, budget: int) -> str:
    """*text* cut to whole lines that fit *budget*.

    Half a claim is worse than none: a truncated sentence still reads like a
    sentence, and the model would answer from it. A budget smaller than the first
    line returns empty rather than a fragment.
    """
    if budget <= 0:
        return ""
    if len(text) <= budget:
        return text
    kept: list[str] = []
    for line in text.splitlines():
        candidate = "\n".join([*kept, line])
        if len(candidate) > budget:
            break
        kept.append(line)
    return "\n".join(kept)


def format_count(count: int, noun: str) -> str:
    """*count* with *noun*, pluralised unless the count is one."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def render_section(heading: str, lines: Sequence[str]) -> str:
    """A heading and its lines. An empty section is the caller's to omit."""
    return "\n".join((heading, *lines))
