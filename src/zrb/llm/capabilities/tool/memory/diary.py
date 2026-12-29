"""The diary write path: a day's claim, handover, body and compaction guards.

A diary entry's id is its date, and every write merges: an omitted argument keeps
the stored value. A replace has to name the body it read and free something; an
append is measured against the day it joins. Both guards exist because a diary is
the one write that can lose another writer's paragraph.
"""

from __future__ import annotations

from zrb.llm.capabilities.tool.memory.common import run_locked_write
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import (
    GLOBAL_SCOPE,
    KIND_DIARY,
    STATUS_ACTIVE,
    Diary,
    append_past_compaction,
    body_error,
    body_limit,
    body_overflow,
    claim_error,
    compact_at,
    date_error,
    digest_body,
    handover_error,
    is_scope_inherited,
    normalize_scope,
    rewrite_not_compacted,
    rewrite_starts_later,
    scope_error,
)
from zrb.llm.contracts.memory.scope import resolve_active_scope


def write_diary(
    day: str,
    claim: str | None,
    handover: str | None,
    source: str | None,
    body: str | None,
    append: bool,
    expected_digest: str | None,
    scope: str | None = None,
) -> str:
    """Write a day. *claim* may be ``None``, which keeps the stored sentence, and
    *expected_digest* is the body a rewrite read.
    """
    for problem in (
        date_error(day),
        claim_error(claim) if claim is not None else None,
        body_error(body, KIND_DIARY),
        handover_error(handover),
        scope_error(scope) if scope is not None else None,
    ):
        if problem:
            return f"{problem} [SYSTEM SUGGESTION]: nothing was written."
    return run_locked_write(
        lambda: _write_diary_locked(
            day, claim, handover, source, body, append, expected_digest, scope
        )
    )


def _write_diary_locked(
    day: str,
    claim: str | None,
    handover: str | None,
    source: str | None,
    body: str | None,
    append: bool,
    expected_digest: str | None,
    scope: str | None = None,
) -> str:
    old = store.load_diary(day)
    scope_refusal = _diary_scope_refusal(old, claim, body, handover, scope)
    if scope_refusal:
        return scope_refusal
    claim = _resolve_claim(claim, old)
    refused = _entry_refusal(day, old, claim, body, append, expected_digest)
    if refused:
        return refused
    body_text = _resolve_body(old, body, append)
    refused = _body_refusal(old, body, body_text, append)
    if refused:
        return refused
    entry = _create_diary_entry(
        old, day, claim or "", handover, source, body_text, scope
    )
    store.save_diary(entry)
    store.git_commit(f"diary: {entry.id}")
    return _describe_write(entry, body, append)


def _entry_refusal(
    day: str,
    old: Diary | None,
    claim: str | None,
    body: str | None,
    append: bool,
    expected_digest: str | None,
) -> str | None:
    """Why the day cannot be written at all, before its body is measured."""
    if old is None and not body:
        return (
            "A new diary entry needs a `body`: the day in the first person, what "
            "it was rather than what happened (the log holds that). "
            "[SYSTEM SUGGESTION]: nothing was written."
        )
    refused = _digest_refusal(
        day, old, expected_digest, body is not None and not append
    )
    if refused:
        return refused
    if claim is None:
        return (
            "A new diary entry needs a `claim`: the day in one line, at most "
            "160 characters. [SYSTEM SUGGESTION]: nothing was written."
        )
    return None


def _body_refusal(
    old: Diary | None, body: str | None, body_text: str, append: bool
) -> str | None:
    """Why the body this write leaves behind may not be stored, or ``None``.

    An append is measured as the whole day it becomes; a rewrite has to free
    something; a write that sends no body carries the stored one over unchanged,
    so there is nothing to measure.
    """
    if append:
        problem = body_overflow(body_text)
        if problem:
            return f"{problem} [SYSTEM SUGGESTION]: nothing was written."
        return _full_page_refusal(old, body_text)
    if body is None:
        return None
    return _rewrite_refusal(old, body_text)


def _describe_write(entry: Diary, body: str | None, append: bool) -> str:
    if append:
        added = len((body or "").strip())
        return (
            f"Appended {added} characters to the day {entry.id} (body "
            f"{len(entry.body)}/{body_limit(KIND_DIARY)} characters)."
        )
    return f"Remembered the day {entry.id} ({len(entry.body)} characters of body)."


def _digest_refusal(
    day: str, old: Diary | None, expected_digest: str | None, replaces: bool
) -> str | None:
    """Why this write may not replace the day, or ``None``.

    Two questions about one danger, asked in the order the caller can answer them.
    A digest that no longer matches means the day moved while it was being read.
    No digest at all on a replace means the page was never read: a session's first
    write of a day has nothing to name, and the optional digest must not read the
    silence as permission.
    """
    if expected_digest is not None:
        return _stale_digest_refusal(day, old, expected_digest)
    if replaces and old is not None:
        return _unread_rewrite_refusal(old)
    return None


def _stale_digest_refusal(
    day: str, old: Diary | None, expected_digest: str
) -> str | None:
    """Why a rewrite read a body the day no longer holds, or ``None``.

    A rewrite replaces the whole page, so the gap between reading the day and
    writing it back is where one writer's paragraph gets overwritten by another's
    stale copy: two reviewers on one day, each compacting what it read. The digest
    is compared under the lock, against the body being replaced, and the refusal
    carries that body — the caller merges instead of guessing at what it missed.
    """
    rel_path = paths.relative(paths.diary_path(day))
    if old is None:
        return (
            f"`{rel_path}` no longer exists, so the body whose digest was "
            f"{expected_digest} is not the one this rewrite would replace. "
            "[SYSTEM SUGGESTION]: nothing was written; send the day as a new "
            "entry."
        )
    current = digest_body(old.body)
    if current == expected_digest:
        return None
    return (
        f"The day moved while you were reading it: `{rel_path}` is no longer "
        f"the body whose digest was {expected_digest}. Nothing was written, and "
        f"nothing of yours is lost — it is still in this transcript. The day now "
        f"reads:\n\n{old.body}\n\n"
        "[SYSTEM SUGGESTION]: merge your paragraph into this body and send the "
        f"rewrite once more with body_digest={current}."
    )


def _unread_rewrite_refusal(old: Diary) -> str:
    """Why a rewrite must name the page it read, with the day it would replace.

    A session's first write of a day has read nothing, so it has no digest to send,
    and a replace carrying none cannot be told from a compaction by a page it never
    opened. Naming the page costs one read, and lets the store refuse a replace it
    cannot measure instead of losing a day it cannot recover.
    """
    digest = digest_body(old.body)
    return (
        "This rewrite replaces a page it does not name, so nothing here can tell a "
        "compaction from an erasure. Nothing was written. The day reads:"
        f"\n\n{old.body}\n\n"
        "[SYSTEM SUGGESTION]: merge your paragraph into that body and send the "
        f'whole back with body_digest="{digest}"; or add a paragraph to the day as '
        'it stands with body_mode="a".'
    )


def _full_page_refusal(old: Diary | None, body: str) -> str | None:
    """Why this paragraph has to wait for the day to be compacted, or ``None``.

    Only an existing day can be too full to grow: a new entry has no page to
    shorten, so it is bounded by the cap alone.
    """
    if old is None:
        return None
    problem = append_past_compaction(body)
    if problem is None:
        return None
    return _compaction_refusal(
        old,
        problem,
        "write the whole day back, then add this paragraph to what you wrote.",
    )


def _rewrite_refusal(old: Diary | None, body: str) -> str | None:
    """Why this rewrite may not replace the day, or ``None``.

    Two shapes of one loss: a rewrite that frees nothing leaves the page as stuck
    as it was, and one that opens the day later has dropped the morning instead of
    compressing it. Both are asked here because a rewrite is the one diary write
    that can lose another writer's paragraph.
    """
    refused = _uncompacted_rewrite_refusal(old, body)
    if refused is not None:
        return refused
    return _late_opening_refusal(old, body)


def _uncompacted_rewrite_refusal(old: Diary | None, body: str) -> str | None:
    """Why this rewrite has to land under the threshold, or ``None``."""
    if old is None:
        return None
    problem = rewrite_not_compacted(old.body, body)
    if problem is None:
        return None
    return _compaction_refusal(
        old,
        problem,
        "land under the threshold: a page below it grows one paragraph at a "
        "time, and a page above it has to come out shorter rather than the "
        "same length.",
    )


def _late_opening_refusal(old: Diary | None, body: str) -> str | None:
    """Why this rewrite has kept less of the day than a compaction, or ``None``."""
    if old is None:
        return None
    problem = rewrite_starts_later(old.body, body)
    if problem is None:
        return None
    return _compaction_refusal(
        old,
        problem,
        "compress the day it read and keep the hour it opened at, rather than "
        "starting the page at the moment you arrived.",
    )


def _compaction_refusal(old: Diary, problem: str, next_step: str) -> str:
    """*problem*, with the day it is about and the call that would answer it.

    The writer holds its own paragraph and never the page, so a refusal that says
    only "too full" leaves it guessing at what to cut — the same reason a stale
    rewrite carries the day it found. Without the digest the answering write is
    the one a second session's paragraph disappears from.
    """
    at = compact_at(KIND_DIARY)
    return (
        f"{problem} Nothing was written. The day reads:\n\n{old.body}\n\n"
        f'[SYSTEM SUGGESTION]: {next_step} Send it as `Remember(id="{old.id}", '
        f'kind="diary", body_mode="w", body_digest="{digest_body(old.body)}", '
        f'body="…")` with the whole under {at} characters, keeping every quoted '
        "moment and the reason behind a decision."
    )


def _resolve_claim(claim: str | None, old: Diary | None) -> str | None:
    """The sentence a diary write stores, or ``None`` when a new day has none.

    Omitted keeps the stored one, the rule every other field follows: a handover
    that moved is not a new answer to what the day was, and a reviewer that never
    read the day must not rewrite its `Today` line.
    """
    if claim is not None:
        return claim
    return old.claim if old is not None else None


def _resolve_body(old: Diary | None, body: str | None, append: bool) -> str:
    """The body this call leaves behind: added to, replaced, or left as it was."""
    if append:
        return _append_paragraph(old.body if old else "", body or "")
    if body is None and old:
        return old.body
    return body or ""


def _append_paragraph(previous: str, paragraph: str) -> str:
    """*paragraph* after *previous*, one blank line apart."""
    if not previous.strip():
        return paragraph.strip()
    return f"{previous.rstrip()}\n\n{paragraph.strip()}"


def _diary_scope_refusal(
    old: Diary | None,
    claim: str | None,
    body: str | None,
    handover: str | None,
    scope: str | None,
) -> str | None:
    """Refuse rewriting or adding handovers to a diary from an incompatible scope.

    - Global diaries (`scope="*"`) remain open to unscoped writes and to
      per-scope handover-only updates (`handovers[scope]`).
    - Project-scoped diaries (`scope != "*"`) reject claim/body rewrites from
      any different scope (including when `scope` is omitted in a session
      resolved to another project) and reject handover updates for scopes that
      do not inherit `old.scope`.
    """
    if old is None:
        return None
    existing = normalize_scope(old.scope)
    is_handover_only = claim is None and body is None and handover is not None
    if scope is None:
        if existing == GLOBAL_SCOPE:
            return None
        wanted = resolve_active_scope()
    else:
        wanted = normalize_scope(scope)
    if is_handover_only:
        if is_scope_inherited(existing, wanted):
            return None
        return (
            f"Diary `{old.id}` is scoped to `{existing}` and cannot store a "
            f"handover for incompatible scope `{wanted}`. [SYSTEM SUGGESTION]: "
            "nothing was written — write a scoped fact or use a global diary."
        )
    if wanted == existing:
        return None
    return (
        f"Diary `{old.id}` is already scoped to `{existing}` and cannot be "
        f"rewritten or widened from scope `{wanted}`. [SYSTEM SUGGESTION]: "
        "nothing was written — record project-specific details as a scoped fact."
    )


def _create_diary_entry(
    old: Diary | None,
    day: str,
    claim: str,
    handover: str | None,
    source: str | None,
    body_text: str,
    scope: str | None = None,
) -> Diary:
    """The day as this write stores it, every omitted field keeping its stored value.

    When *scope* is provided alongside *handover* (and is not ``*``), the
    handover is stored under ``handovers[scope]`` while preserving other scopes'
    handovers for the same day.
    """
    handovers = dict(old.handovers) if old else {}
    global_handover = old.handover if old else ""
    if handover is not None:
        normalized = normalize_scope(
            scope
            if scope is not None
            else (old.scope if old is not None else GLOBAL_SCOPE)
        )
        if normalized == GLOBAL_SCOPE:
            global_handover = handover
        elif handover.strip():
            handovers[normalized] = handover.strip()
        else:
            handovers.pop(normalized, None)
    if old is None:
        entry_scope = normalize_scope(scope) if scope is not None else GLOBAL_SCOPE
    else:
        entry_scope = old.scope
    return Diary(
        id=day,
        claim=claim,
        scope=entry_scope,
        handover=global_handover,
        handovers=handovers,
        status=STATUS_ACTIVE,
        source=source if source is not None else (old.source if old else ""),
        updated=store.now(),
        body=body_text,
    )
