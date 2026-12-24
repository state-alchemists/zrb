"""Journal notes into facts: one fact per note, ids derived from slugs."""

from __future__ import annotations

import os
import re

from zrb.llm.contracts.memory import store
from zrb.llm.contracts.memory.migrate_text import (
    WITHHELD_CLAIM,
    cut_at_word,
    first_sentence,
)
from zrb.llm.contracts.memory.model import (
    KIND_FACT,
    MAX_CLAIM_CHARS,
    MAX_FACT_BODY_CHARS,
    MAX_ID_CHARS,
    STATUS_ACTIVE,
    STATUS_RETIRED,
    Fact,
    id_error,
    injection_reason,
    is_date_shaped,
    split_document,
)

NOTE_CATEGORIES = ("user", "agent", "preferences", "projects", "technical")

# A journal note's own headline, then its Finding's first sentence.
_HUD_LINE = re.compile(r"^hud_line:\s*(.+)$", re.MULTILINE)
_FINDING = re.compile(r"\*\*Finding:\*\*\s*(.+?)(?:\n\n|\Z)", re.DOTALL)
_TITLE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_SUPERSEDED = "superseded"
_NOT_STATED = "not stated"


def migrate_category(
    source: str,
    category: str,
    taken: set[str],
    existing: set[str],
    dry_run: bool,
    unreadable: set[str],
) -> dict[str, int]:
    """One category's notes as facts. *taken* spans every category: an id is a
    subject, and two categories may hold one."""
    written = {"facts": 0, "retired": 0}
    directory = os.path.join(source, category)
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return written
    for name in names:
        if not name.endswith(".md") or name == "index.md":
            continue
        path = os.path.join(directory, name)
        text = store.read_document_strict(path)
        if text is None:
            unreadable.add(path)
            continue
        fact = _fact_from_note(text, category, taken, existing)
        if fact is None:
            continue
        taken.add(fact.id)
        written["retired" if fact.status == STATUS_RETIRED else "facts"] += 1
        if not dry_run:
            store.save_fact(fact)
    return written


def _fact_from_note(
    text: str, category: str, taken: set[str], existing: set[str]
) -> Fact | None:
    front, body = split_document(text)
    slug = front.get("slug", "").strip()
    if not slug:
        return None
    # The store's own subject wins: its claim is newer than the journal's.
    if _base_id(slug) in existing:
        return None
    claim = _claim_of(front, body)
    if not claim:
        return None
    return Fact(
        id=_unique_id(slug, category, taken),
        claim=claim,
        kind=KIND_FACT,
        status=STATUS_RETIRED if front.get("status") == _SUPERSEDED else STATUS_ACTIVE,
        pin=front.get("pinned", "").strip().lower() == "true",
        tags=_tags_of(front, category),
        applies_when=_condition_of(front),
        source="migrated",
        updated=front.get("updated", "").strip() or store.now(),
        reason="stale" if front.get("status") == _SUPERSEDED else "",
        retired_on=store.today() if front.get("status") == _SUPERSEDED else "",
        body=_body_of(body),
    )


def _claim_of(front: dict[str, str], body: str) -> str:
    """The note's headline, in the order the journal itself ranked them.

    A candidate whose text reads as an instruction is skipped, so a tainted
    hud_line falls through to the Finding and then to the title. When all three
    are tainted the entry keeps a stand-in rather than being dropped.
    """
    candidates: list[str] = []
    hud_line = front.get("hud_line", "").strip()
    if hud_line:
        candidates.append(hud_line)
    finding = _FINDING.search(body)
    if finding:
        candidates.append(first_sentence(finding.group(1)))
    title = _TITLE.search(body)
    if title:
        candidates.append(title.group(1).strip())
    for candidate in candidates:
        text = cut_at_word(candidate, MAX_CLAIM_CHARS)
        if text and injection_reason(text) is None:
            return text
    return WITHHELD_CLAIM if candidates else ""


def _unique_id(slug: str, category: str, taken: set[str]) -> str:
    """*slug* as an id, category-prefixed when two categories share one."""
    base = _base_id(slug)
    if base not in taken and not id_error(base):
        return base
    prefixed = _slugify(f"{category}-{slug}")
    if prefixed not in taken and not id_error(prefixed):
        return prefixed
    root = prefixed[: MAX_ID_CHARS - 3].strip("-")
    suffix = 2
    while f"{root}-{suffix}" in taken:
        suffix += 1
    return f"{root}-{suffix}"


def _base_id(slug: str) -> str:
    """A fact id for *slug* — never date-shaped.

    A date names a diary entry and nothing else; a migrated note whose slug is a
    date would otherwise create `facts/<date>.md` beside that day's entry, and
    `Forget(<date>)` would reach the fact while `Remember(<date>)` reaches the
    diary. A malformed date (`2024-02-30`) has the same shape and the same
    problem, so the test is the shape rather than a real calendar day.
    """
    base = _slugify(slug)
    return _slugify(f"fact-{slug}") if is_date_shaped(base) else base


def _slugify(value: str) -> str:
    collapsed = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return collapsed[:64].strip("-") or "note"


def _tags_of(front: dict[str, str], category: str) -> tuple[str, ...]:
    keywords = [
        word.strip()
        for word in front.get("keywords", "").split(",")
        if word.strip() and len(word.strip()) > 2
    ]
    return tuple([category, *keywords[:6]])


def _condition_of(front: dict[str, str]) -> str:
    value = front.get("applies_when", "").strip()
    return "" if value == _NOT_STATED else value


def _body_of(body: str) -> str:
    """The note without its title and its derived sections, as evidence."""
    kept: list[str] = []
    for line in body.splitlines():
        if line.startswith("## "):
            break
        kept.append(line)
    text = "\n".join(kept).strip()
    if text.startswith("# "):
        text = text.split("\n", 1)[1].strip() if "\n" in text else ""
    return text[:MAX_FACT_BODY_CHARS]
