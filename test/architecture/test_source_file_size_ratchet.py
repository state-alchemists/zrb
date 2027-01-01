"""Source files stay small enough to read in one sitting.

A module over ~500 lines should justify itself in review: it usually holds more
than one job. That soft target lives in Coding Conventions; this test enforces
the hard ceiling of 600, which leaves room for a cohesive module (one class, a
table of settings, a family of data shapes) and still stops a file from growing
into several.

`OVERSIZED` lists the files already past the ceiling, each pinned at its current
length. A listed file may only shrink, and its entry goes once the file is back
under the ceiling, so the list only empties. Split by concern, not by line
count: the new module needs its own job and explicit dependencies.

Like the complexity, facade and constructor budgets, the list is the baseline,
so an edit to it is the exception a reviewer sees: adding a file or raising a
number needs a one-line reason beside the entry, and a new module past the
ceiling is split rather than added.
"""

from pathlib import Path

SRC_ROOT = Path(__file__).parents[2] / "src" / "zrb"

MAX_SOURCE_FILE_LINES = 600

OVERSIZED = {
    # A facade: its length is public surface, held by test_facade_size_budget.py.
    "llm/presentation/ui/base/ui.py": 848,
    "llm/capabilities/hook/builtin/memory_review_batch.py": 770,
    "llm/contracts/memory/validation.py": 766,
    # A facade: its length is public surface, held by test_facade_size_budget.py.
    "llm/presentation/ui/default/ui.py": 696,
    # A table of CFG settings, mostly user-facing docs, with no logic to move.
    "config/mixins/llm/dictation.py": 669,
    "llm/capabilities/prompt/memory_context.py": 637,
    "llm/contracts/shared/request_snapshot.py": 633,
    "llm/contracts/memory/search.py": 631,
    "llm/contracts/util/stream_response.py": 612,
}


def test_no_source_file_exceeds_its_line_budget():
    lengths = _count_source_lines()
    over = {
        name: n
        for name, n in lengths.items()
        if n > OVERSIZED.get(name, MAX_SOURCE_FILE_LINES)
    }
    assert not over, (
        f"source file(s) over their line budget: {over}. A new file may not pass "
        f"{MAX_SOURCE_FILE_LINES} lines and a file in OVERSIZED may not grow. "
        "Split it by concern (docs/contributing/coding-conventions.md → Code in "
        "the small)."
    )


def test_oversized_entries_are_still_oversized():
    lengths = _count_source_lines()
    stale = {
        name: lengths.get(name)
        for name in OVERSIZED
        if lengths.get(name, 0) <= MAX_SOURCE_FILE_LINES
    }
    assert not stale, (
        f"OVERSIZED entries no longer past the ceiling (or gone): {stale}. "
        "Delete them so the file keeps the normal budget."
    )


def test_oversized_entries_are_pinned_at_the_current_length():
    lengths = _count_source_lines()
    loose = {
        name: (budget, lengths[name])
        for name, budget in OVERSIZED.items()
        if MAX_SOURCE_FILE_LINES < lengths.get(name, 0) < budget
    }
    assert not loose, (
        f"OVERSIZED entries above the file's length (budget, actual): {loose}. "
        "Lower each budget to the actual length so the file cannot grow back."
    )


def _count_source_lines() -> dict[str, int]:
    return {
        path.relative_to(SRC_ROOT).as_posix(): len(
            path.read_text(encoding="utf-8").splitlines()
        )
        for path in SRC_ROOT.rglob("*.py")
    }
