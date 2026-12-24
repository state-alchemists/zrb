"""How the finish gate reads a judge's answer: its closing line, through a
label or emphasis.

The gate's own decisions live in `test_finish_nudge.py`; these are the reading
of the one line it decides from.
"""

import pytest

from zrb.llm.capabilities.hook.builtin.finish_nudge_verdict import (
    VERDICTS,
    read_verdict,
)
from zrb.llm.contracts.shared.prompt_text import get_prompt


# These pin the shapes a live judge was measured to send: one line, sometimes
# labelled, sometimes emphasised, and the label must never turn prose into a
# verdict. `test_a_labelled_verdict_still_blocks_the_turn` in the gate's own file
# proves the same reading end to end.
@pytest.mark.parametrize(
    "report, expected",
    [
        ("done", ("done", "")),
        (
            "unfinished — the parser tests were never run.",
            ("unfinished", "the parser tests were never run."),
        ),
        ("Verdict: unfinished — run the suite.", ("unfinished", "run the suite.")),
        ("**Verdict:** not-mine", ("not-mine", "")),
        # A model marks the label, not the word: the emphasis can sit either
        # side of the colon, and either way it is the same label.
        ("**Verdict**: unfinished — run it", ("unfinished", "run it")),
        ("__Verdict__: done", ("done", "")),
        ("`Verdict`: unfinished — run it", ("unfinished", "run it")),
        # Emphasis around the word itself must not end up in the detail.
        (
            "**unfinished** — the diff was never read",
            ("unfinished", "the diff was never read"),
        ),
        ("Answer: done", ("done", "")),
        (
            "Final verdict — unfinished: the diff was never read",
            ("unfinished", "the diff was never read"),
        ),
        ("It looks broadly fine to me.", ("", "")),
        ("Verdict: it looks broadly fine", ("", "")),
    ],
)
def test_the_verdict_line_is_read_through_its_label(report, expected):
    assert read_verdict(report) == expected


def test_the_prompt_asks_for_a_closing_verdict_line():
    """The judge answers in text, so the prompt names the words and asks for
    them on the reply's last line, which is the line `read_verdict` reads."""
    text = get_prompt("finish_nudge")

    assert "End your reply with one line" in text
    for word in VERDICTS:
        assert f"`{word}`" in text
