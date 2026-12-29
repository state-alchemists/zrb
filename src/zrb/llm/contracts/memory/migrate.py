"""Move a journal store into the memory store, once.

The journal kept one note per finding under five category directories, one
activity file per day, and a handover paragraph at the foot of a day. Memory keeps
one fact per subject, one diary entry per day, and one log line per event.

The migration is *additive*: it reads the notes directory (`LLM_NOTES_DIR`,
`~/.zrb/llm-notes` by default), writes the store inside it (`memory-v1`), and
never touches or deletes the notes. That is deliberate — the old store is the
evidence for the new one, and a migration that destroys its input cannot be
re-run after a bug.

Five rules:

* **The claim is the journal's own headline.** A note's `hud_line`, else the first
  sentence of its `**Finding:**`, else the note's title. Where a hud_line is over
  the limit it is cut at a word boundary rather than rejected: losing the tail of
  a sentence is better than losing the note.
* **A retired note stays retired.** A superseded note becomes a retired fact with
  `reason: stale`, so "what did I believe" survives.
* **The handover is the diary.** A day whose file carries a handover becomes a
  diary entry with that text as the handover and its first sentence as the claim.
  A day with no handover gets no entry: deriving a claim from the log would be a
  guess wearing a date.
* **Run it twice, get the same store.** Ids are derived from slugs, dates from
  filenames, and a second run revises rather than appends.
* **What gets injected is sanitized; evidence is not.** A claim and a handover are
  read back inside a future prompt, so a journal note whose headline or handover
  carries a prompt-injection marker gets a neutral line instead of that text: the
  entry survives, the words do not. A body is never injected, so it is bounded and
  kept as it was.
"""

from __future__ import annotations

import argparse
import os

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, render, store
from zrb.llm.contracts.memory.migrate_journal import migrate_handovers, migrate_log
from zrb.llm.contracts.memory.migrate_notes import NOTE_CATEGORIES, migrate_category
from zrb.llm.contracts.memory.model import (
    KIND_FACT,
    KIND_LOOP,
    is_expired,
    parse_iso_date,
)


def migrate(journal_dir: str | None = None, dry_run: bool = False) -> dict[str, int]:
    """Copy *journal_dir* into the memory store. Returns what it wrote."""
    source = os.path.abspath(os.path.expanduser(journal_dir or paths.notes_dir()))
    if not os.path.isdir(source):
        return {"facts": 0, "retired": 0, "diary": 0, "log_lines": 0}
    if dry_run:
        return _migrate_all(source, dry_run=True)
    paths.ensure_store()
    # One critical section for the whole copy: a reviewer running in another
    # session must not interleave with it, and the log merge below reads what it
    # is about to write.
    with store.locked():
        counts = _migrate_all(source, dry_run=False)
        _fit_and_write_core(counts)
        if counts["unreadable"]:
            _report_unreadable(counts["unreadable"])
        store.git_commit("migrate: notes")
    return counts


def convert_if_needed() -> None:
    """Read unconverted notes into the store, once.

    Called on first use rather than by a command the user has to know about: an
    upgrade that silently starts an empty memory looks exactly like a memory that
    was lost.

    The pass is additive — it never edits or deletes a note — and it skips an id
    the store already holds, so a run interrupted by a crash continues on the
    next start rather than duplicating. The marker is written inside the same
    critical section and only after the pass, so a half-converted directory never
    claims to be converted.
    """
    if not paths.should_convert():
        return
    with store.locked():
        if paths.is_converted():
            return
        counts = _migrate_all(paths.notes_dir(), dry_run=False)
        _fit_and_write_core(counts)
        if counts["unreadable"]:
            # Readable notes are already written. Keep the directory
            # unconverted so an unreadable note that becomes readable later is
            # retried; a marker would make this the last run that ever tries.
            _report_unreadable(counts["unreadable"])
        else:
            paths.mark_converted()
        store.git_commit("memory: convert the notes on first use")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Move a journal into the memory store."
    )
    parser.add_argument("--from", dest="source", default=None, help="journal directory")
    parser.add_argument("--dry-run", action="store_true", help="count, write nothing")
    arguments = parser.parse_args()
    counts = migrate(arguments.source, arguments.dry_run)
    state = "would write" if arguments.dry_run else "wrote"
    print(
        f"{state} {counts['facts']} facts, {counts['retired']} retired, "
        f"{counts['diary']} diary entries and {counts['log_lines']} log lines into "
        f"{paths.memory_dir()}"
    )
    return 0


def _fit_and_write_core(counts: dict[str, int]) -> None:
    counts["unpinned"], counts["converted"] = _fit_core()
    store.write_core()


def _report_unreadable(count: int) -> None:
    """Say what the pass could not read; the next start tries those files again.

    A file here is a note or a log day: both are read before they are written,
    so both are reported rather than overwritten.
    """
    CFG.LOGGER.warning(
        f"Memory migration could not read {count} file(s); the readable ones "
        "were migrated, and the unreadable ones will be retried on the next start."
    )


def _fit_core() -> tuple[int, int]:
    """Make the core fit the cap; return `(unpinned, converted)`.

    `remember` refuses an over-cap pin, but a migration cannot refuse: dropping
    the note would lose the knowledge it exists to carry. It shrinks the core
    instead, in two steps, from the highest id down so two runs agree:

    1. a pinned fact is unpinned — it stays searchable and out of the block;
    2. if only loops are left, the highest-id loop becomes a fact. A loop always
       renders, so there is no third step, and the claim itself is unchanged: a
       loop's text already says what is owed.

    The measurement is the widest render the block can ever make, with every
    open loop's age marker drawn at the width it will reach. Today's dated
    render is still a snapshot: a loop updated six days ago fits it and gains a
    marker tomorrow, so a store migration called a fit is one the block cuts
    later. The file written afterwards stays day-free: the file records the
    claim, the block reports its age.
    """
    cap = CFG.LLM_MEMORY_CORE_MAX_CHARS
    unpinned = 0
    converted = 0
    today_day = store.today()
    today_date = parse_iso_date(today_day)
    while True:
        facts = store.load_facts()
        if len(render.render_widest_core(facts, as_of_day=today_day)) <= cap:
            return unpinned, converted
        live = [
            fact
            for fact in facts
            if not (today_date is not None and is_expired(fact.until, today_date))
        ]
        pinned = sorted((fact for fact in live if fact.pin), key=lambda f: f.id)
        if pinned:
            victim = pinned[-1]
            victim.pin = False
            store.save_fact(victim)
            unpinned += 1
            continue
        loops = sorted(
            (fact for fact in live if fact.kind == KIND_LOOP), key=lambda f: f.id
        )
        if not loops:
            return unpinned, converted
        victim = loops[-1]
        victim.kind = KIND_FACT
        store.save_fact(victim)
        converted += 1


def _migrate_all(source: str, dry_run: bool) -> dict[str, int]:
    counts = {"facts": 0, "retired": 0, "diary": 0, "log_lines": 0}
    # Two different sets, for two different reasons. `existing` is what the store
    # already holds — its claim is newer than the journal's, so the note is
    # skipped. `taken` is what this run has written, so two journal notes that
    # slugify alike still both arrive, the second under its category's prefix.
    existing = {fact.id for fact in store.load_facts(include_retired=True)}
    taken: set[str] = set()
    unreadable: set[str] = set()
    for category in NOTE_CATEGORIES:
        written = migrate_category(
            source, category, taken, existing, dry_run, unreadable
        )
        counts["facts"] += written["facts"]
        counts["retired"] += written["retired"]
    counts.update(migrate_log(source, dry_run, unreadable))
    counts.update(migrate_handovers(source, dry_run, unreadable))
    counts["unreadable"] = len(unreadable)
    return counts


if __name__ == "__main__":
    raise SystemExit(main())
