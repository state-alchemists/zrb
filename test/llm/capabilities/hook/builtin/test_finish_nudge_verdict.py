"""How the finish gate reads a judge's answer: through its label, out of a
shape, and the words either way.

The gate's own decisions live in `test_finish_nudge.py`; these are the reading
of the one line it decides from.
"""

from typing import get_args

import pytest

from zrb.llm.capabilities.hook.builtin.finish_nudge import (
    _VERDICTS,
    FinishVerdict,
    _shaped_report,
    _verdict,
)
from zrb.llm.capabilities.hook.contracts.interface import HookResult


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
    assert _verdict(report) == expected


@pytest.mark.parametrize(
    "modifications, output, expected",
    [
        (
            {"verdict": "unfinished", "detail": "the suite was never run"},
            "",
            "unfinished — the suite was never run",
        ),
        ({"verdict": "done"}, '{"verdict": "done"}', "done"),
        # No shape at all — a judge that answered in prose is read as before.
        ({}, "unfinished — never read the diff", "unfinished — never read the diff"),
        ({"verdict": ""}, "it looks broadly fine", "it looks broadly fine"),
    ],
)
def test_a_shaped_answer_is_written_back_as_the_line_the_gate_reads(
    modifications, output, expected
):
    result = HookResult(success=True, output=output, modifications=modifications)
    assert _shaped_report(result) == expected


@pytest.mark.parametrize(
    "written, expected",
    [
        ("done", "done"),
        ("Unfinished.", "unfinished"),
        (" not-mine ", "not-mine"),
        ("**done**", "done"),
    ],
)
def test_the_shape_accepts_the_word_written_loosely(written, expected):
    """A model that answers in shape should not fail where prose passes."""
    assert FinishVerdict(verdict=written).verdict == expected


def test_the_shape_names_the_words_the_gate_reads():
    """The schema's words and the reader's words are one list, not two."""
    words = get_args(FinishVerdict.model_fields["verdict"].annotation)
    assert tuple(words) == _VERDICTS
