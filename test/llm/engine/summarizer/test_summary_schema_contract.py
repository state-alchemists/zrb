"""The prompt and the code agree about the snapshot's sections.

`conversational_summarizer.md` is what the model is asked to produce;
`SNAPSHOT_SECTIONS` is what the machinery validates, and `SNAPSHOT_DROP_ORDER`
is the order in which it gives sections up under cap pressure. Nothing in the
prompt and nothing in that validation catches a section name changed in one
place only, and a prompt asking for sections that restate each other still
passes.
"""

import pathlib
import re

from zrb.llm.engine.summarizer.history_summarizer.summary_snapshot import (
    SNAPSHOT_DROP_ORDER,
    SNAPSHOT_SECTIONS,
    find_snapshot_problem,
)

PROMPT = (
    pathlib.Path(__file__).parents[4]
    / "src"
    / "zrb"
    / "llm"
    / "contracts"
    / "shared"
    / "markdown"
    / "conversational_summarizer.md"
)


def _schema_sections() -> list[str]:
    """The tags of the Output Schema block, in the order the prompt writes them."""
    text = PROMPT.read_text(encoding="utf-8")
    schema = text.split("```xml", 1)[1].split("```", 1)[0]
    return re.findall(r"<([a-z_]+)>", schema)


def test_the_prompt_asks_for_exactly_the_sections_the_code_validates():
    sections = _schema_sections()

    assert sections[0] == "state_snapshot"
    assert sections[1:] == list(SNAPSHOT_SECTIONS)


def test_every_droppable_section_is_a_real_section():
    for section in SNAPSHOT_DROP_ORDER:
        assert section in SNAPSHOT_SECTIONS


def test_the_sections_that_resume_the_work_are_never_dropped():
    """Where we are, what was in flight, what comes next and what is unanswered
    are the reason a summary exists; a cap is paid for with the record."""
    for section in ("where_we_are", "now", "next", "open_questions"):
        assert section not in SNAPSHOT_DROP_ORDER


def test_a_snapshot_missing_a_section_is_reported():
    complete = (
        "<state_snapshot>"
        + "".join(f"<{section}>x</{section}>" for section in SNAPSHOT_SECTIONS)
        + "</state_snapshot>"
    )

    assert not find_snapshot_problem(complete)
    assert find_snapshot_problem(complete.replace("<next>x</next>", ""))


def test_the_prompt_says_an_earlier_snapshot_is_merged_not_rewritten():
    """Compaction re-reads the previous summary on every round. The prompt has
    to say that it is a merge source: one copy of each section, newest wins."""
    text = PROMPT.read_text(encoding="utf-8")

    assert "merge source" in text
    assert "exactly one copy of each section" in text
    assert "newer" in text or "newest" in text


def test_the_prompt_says_a_section_with_nothing_to_say_is_written_empty():
    """The validator needs every section tag present, and a model omits an empty
    one — most often `<active_skills>` — unless told not to. The prompt shows the
    long form because the self-closed tag carries neither tag the check looks for."""
    text = PROMPT.read_text(encoding="utf-8")

    assert "written empty" in text
    assert "<active_skills></active_skills>" in text
    empty_long = (
        "<state_snapshot>"
        + "".join(f"<{section}></{section}>" for section in SNAPSHOT_SECTIONS)
        + "</state_snapshot>"
    )
    empty_self_closed = (
        "<state_snapshot>"
        + "".join(f"<{section}/>" for section in SNAPSHOT_SECTIONS)
        + "</state_snapshot>"
    )
    assert not find_snapshot_problem(empty_long)
    assert find_snapshot_problem(empty_self_closed)
