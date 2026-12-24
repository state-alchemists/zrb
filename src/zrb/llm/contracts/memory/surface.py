"""What memory was put in front of a turn, and whether the turn reached for it.

The store can be counted from the outside by what it holds, and that number says
nothing about whether a claim saved a turn or was noise: thousands of active
claims and no way to tell a good one from an unread one. This is the missing half
— a ledger of what was *surfaced*, and a mark on the ones the reply then named.

Two events, both cheap, both append-only:

* **surfaced** — a layer put claim ids in front of the model. `source` says which
  layer, because a claim shown by the block every turn and a claim recalled once
  by a cue are not the same evidence.
* **cited** — a reply named one back. That is the floor of *used*: a claim can
  steer a turn without being named, and a claim named can be disagreed with. It
  is still the only signal available without a second model call per turn, and
  the ratio across thousands of turns is what makes it readable.

Every line names the conversation it belongs to, and a reply is matched only
against what *its own* conversation was shown since that conversation last
replied. Without that, a word that happens to be a stored id would be counted as
a citation for a claim some other session saw a fortnight ago.

The ledger lives in the store's state directory, which git already ignores: it is
this machine's bookkeeping about a conversation, not a claim about the world.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from zrb.llm.contracts.memory import paths
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.util.file_lock import FileLockCancelled, FileLockTimeout, hold_file_lock
from zrb.util.owner_only import makedirs_owner_only

SURFACE_FILE = "surface.jsonl"

# Which layer showed the claim. One word each, because a summary splits on it.
SOURCE_CORE = "core"
SOURCE_DELTA = "delta"
SOURCE_RECALL = "recall"

# Bytes kept before the ledger is halved: about four thousand lines, weeks of
# heavy use. A size, not a line count, so an append decides with one `stat` and
# never reads the ledger back; halving rather than dropping one keeps the rewrite
# rare, and the oldest lines are the ones a recent window no longer reads. The
# cap also bounds what each reply's boundary and `/usage` read.
_MAX_BYTES = 512 * 1024

# How long an append waits for another writer before giving the measurement up.
# A turn's path is not the place to wait on bookkeeping.
_LOCK_TIMEOUT_SECONDS = 2.0

# The window a summary reads when the caller names none: long enough to see a
# claim that was surfaced a fortnight ago and answered nothing.
DEFAULT_WINDOW_DAYS = 30

# An id in prose stands alone: `umg-config` must not be found inside
# `umg-config-freeze`, which is a different claim.
_ID_BEFORE = r"(?<![0-9a-z-])"
_ID_AFTER = r"(?![0-9a-z-])"


@dataclass(frozen=True)
class SurfaceSummary:
    """What a window surfaced, and how much of it came back.

    Counted per showing, not per claim: a claim surfaced on ten turns and named
    on one is ten surfaced and one cited, which is the evidence the sweep reads
    ("surfaced fifty times and never cited"). `by_source` counts showings per
    layer, so a block that shows the same claims every turn cannot be read as
    the cue's own doing; `by_claim` is each claim's (surfaced, cited).
    """

    surfaced: int
    cited: int
    by_source: dict[str, int] = field(default_factory=dict)
    by_claim: dict[str, tuple[int, int]] = field(default_factory=dict)

    @property
    def share(self) -> float:
        """The cited fraction of what was surfaced, or 0.0 when nothing was."""
        return self.cited / self.surfaced if self.surfaced else 0.0


def surface_path() -> str:
    """The ledger's path: store bookkeeping, so it sits beside the state files."""
    return os.path.join(paths.memory_dir(), paths.STATE_DIR, SURFACE_FILE)


def record_surfaced(
    claim_ids: "list[str] | tuple[str, ...]",
    source: str,
    at: datetime | None = None,
    session: str | None = None,
) -> None:
    """Append one line saying these ids were put in front of the model.

    Best effort, like every other write on a turn's path: a ledger that cannot be
    appended is a measurement lost, and failing the turn over it would cost more.
    """
    ids = [claim_id for claim_id in dict.fromkeys(claim_ids) if claim_id]
    if ids:
        _append(
            {
                "at": _stamp(at),
                "session": _session_key(session),
                "source": source,
                "ids": ids,
            }
        )


def record_cited(
    text: str, at: datetime | None = None, session: str | None = None
) -> None:
    """Mark the surfaced claims that *text* names back.

    Only an id this conversation has been shown since its own last reply can be
    cited, so a reply that happens to contain a slug-like word is not evidence of
    anything, and a claim already counted is not counted again until it is
    surfaced afresh.

    A reply that names none of them is written down too, with an empty list: it
    is the boundary that ends what was pending. Without it a claim surfaced and
    ignored would stay pending, and a later reply naming it for another reason
    would be counted as citing the old surface. Nothing is written when nothing
    was pending, so a turn the ledger has no stake in costs no line.

    *at* is when the turn ended, and the ledger is read in time order rather than
    file order. The hook that calls this runs in the background, so the next
    prompt's recall can write its line first; read by time, that later surface
    is neither a candidate for this reply nor cleared by its boundary.
    """
    key = _session_key(session)
    stamp = _stamp(at)
    pending = _pending_ids(key, until=_parse_time(stamp))
    if not pending:
        return
    cited = sorted(cited_ids(text or "", pending))
    _append({"at": stamp, "session": key, "cited": cited})


def cited_ids(
    text: str, claim_ids: "set[str] | list[str] | tuple[str, ...]"
) -> set[str]:
    """The ids of *claim_ids* that appear in *text* as whole ids."""
    return {
        claim_id
        for claim_id in claim_ids
        if claim_id
        and re.search(
            f"{_ID_BEFORE}{re.escape(claim_id)}{_ID_AFTER}", text, re.IGNORECASE
        )
    }


def summarize(
    days: int = DEFAULT_WINDOW_DAYS,
    today: date | None = None,
    source: str | None = None,
    session: str | None = None,
) -> SurfaceSummary:
    """Surfaced and cited counts over the last *days*, per showing and per source.

    *source* restricts the summary to one layer, which is what a report of the
    cue's own hit rate needs: the block re-shows the same claims every turn and
    would otherwise drown it. *session* restricts it to one conversation.

    A citation is credited to the surface it answered, not to the id: the ledger
    is replayed per conversation, the way `record_cited` read it, so a claim one
    conversation recalled is not counted as cited because another conversation,
    or another layer, named it.
    """
    since = (today or date.today()) - timedelta(days=max(days, 0))
    tally = _Tally()
    pending: dict[str, dict[str, list[str | None]]] = {}
    for entry in _read_in_time_order(session):
        if not _is_counted(entry, since, session):
            continue
        waiting = pending.setdefault(str(entry.get("session") or ""), {})
        if isinstance(entry.get("cited"), list):
            tally.credit(entry["cited"], waiting)
            waiting.clear()
        else:
            tally.show(entry, source, waiting)
    return tally.summary()


class _Tally:
    """The running counts of one summary, per showing.

    A showing waits in its conversation's pending set until the next reply; the
    reply credits the showings of each id it named. A showing by another layer
    than the one asked for waits under ``None``: the reply still clears it, but a
    citation of it belongs to that layer, not this one.
    """

    def __init__(self) -> None:
        self.by_source: dict[str, int] = {}
        self.shown: dict[str, int] = {}
        self.cited: dict[str, int] = {}

    def show(
        self, entry: dict, source: str | None, waiting: "dict[str, list[str | None]]"
    ) -> None:
        entry_source = str(entry.get("source") or "")
        is_wanted = source is None or entry_source == source
        for claim_id in entry.get("ids") or ():
            if not isinstance(claim_id, str):
                continue
            waiting.setdefault(claim_id, []).append(entry_source if is_wanted else None)
            if is_wanted:
                self.shown[claim_id] = self.shown.get(claim_id, 0) + 1
                self.by_source[entry_source] = self.by_source.get(entry_source, 0) + 1

    def credit(
        self, claim_ids: "list[object]", waiting: "dict[str, list[str | None]]"
    ) -> None:
        for claim_id in claim_ids:
            if not isinstance(claim_id, str):
                continue
            showings = sum(1 for item in waiting.get(claim_id, ()) if item is not None)
            if showings:
                self.cited[claim_id] = self.cited.get(claim_id, 0) + showings

    def summary(self) -> SurfaceSummary:
        return SurfaceSummary(
            surfaced=sum(self.shown.values()),
            cited=sum(self.cited.values()),
            by_source=dict(self.by_source),
            by_claim={
                claim_id: (count, self.cited.get(claim_id, 0))
                for claim_id, count in self.shown.items()
            },
        )


def _is_counted(entry: dict, since: date, session: str | None) -> bool:
    """Whether a line is inside the window and inside the conversation asked for."""
    if session is not None and entry.get("session") != session:
        return False
    return _is_within(entry, since)


def _pending_ids(session: str, until: datetime | None = None) -> set[str]:
    """The ids *session* was shown since it last replied.

    Reading forward, a `surfaced` line adds and a `cited` line clears: what a
    reply can legitimately cite is what arrived after the previous one. A line
    written before this rule names no session, and belongs to nobody's set.
    """
    pending: set[str] = set()
    for entry in _read_in_time_order(session):
        if entry.get("session") != session:
            continue
        moment = _parse_time(entry.get("at"))
        if until is not None and moment is not None and moment > until:
            break
        if isinstance(entry.get("cited"), list):
            pending.clear()
            continue
        for claim_id in entry.get("ids") or ():
            if isinstance(claim_id, str):
                pending.add(claim_id)
    return pending


def _session_key(session: str | None) -> str:
    """The conversation a line belongs to; the ambient one when none is named."""
    return session or get_session_ownership_key()


def _is_within(entry: dict, since: date) -> bool:
    raw = entry.get("at")
    if not isinstance(raw, str):
        return False
    try:
        return datetime.fromisoformat(raw).date() >= since
    except ValueError:
        return False


def _stamp(at: datetime | None) -> str:
    """The line's time, to the microsecond: the ledger is replayed in this order,
    and a reply's boundary and the next prompt's recall can share a second."""
    return _aware(at or datetime.now()).isoformat()


def _aware(moment: datetime) -> datetime:
    """*moment* with a zone; a naive one is read as local time."""
    return moment if moment.tzinfo is not None else moment.astimezone()


def _parse_time(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        return _aware(datetime.fromisoformat(raw))
    except ValueError:
        return None


def _read_in_time_order(session: str | None = None) -> "list[dict]":
    """Every readable line, ordered by its stamp; file order breaks a tie.

    A line without a readable stamp keeps its place at the front: it cannot be
    placed, and the window drops it anyway. *session* keeps that conversation's
    lines only.
    """
    entries = _read_entries(session)
    floor = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(entries, key=lambda entry: _parse_time(entry.get("at")) or floor)


def _append(entry: dict) -> None:
    """One JSON line, appended under the ledger's own lock.

    The lock is for the trim: it reads the ledger and replaces it, and an append
    landing between the two would go to the file being replaced and be lost. A
    writer that cannot get the lock in `_LOCK_TIMEOUT_SECONDS` drops the line,
    because a turn does not wait on a measurement. Readers take no lock: a torn
    line is skipped rather than repaired. A line left unterminated by a crash is
    closed before this one starts, so it does not swallow the good line after it.
    """
    path = surface_path()
    try:
        makedirs_owner_only(os.path.dirname(path))
        with hold_file_lock(f"{path}.lock", timeout=_LOCK_TIMEOUT_SECONDS):
            _trim(path)
            _write_line(path, entry)
    except (OSError, FileLockTimeout, FileLockCancelled):
        return


def _write_line(path: str, entry: dict) -> None:
    with open(path, "a+b") as f:
        f.seek(0, os.SEEK_END)
        prefix = b""
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                prefix = b"\n"
        f.write(prefix + json.dumps(entry, ensure_ascii=False).encode("utf-8") + b"\n")


def _trim(path: str) -> None:
    """Halve the ledger when it outgrows the cap, keeping the newer half.

    Written to a temporary file and moved into place: truncating in the middle of
    another process's append would lose that line, and a reader during the
    truncation would see an empty ledger. The caller holds the ledger's lock, so
    no append lands between the read and the replace.
    """
    try:
        if os.path.getsize(path) < _MAX_BYTES:
            return
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return
    temporary = f"{path}.trim"
    try:
        with open(temporary, "w", encoding="utf-8") as f:
            f.writelines(lines[len(lines) // 2 :])
        os.replace(temporary, path)
    except OSError:
        try:
            os.remove(temporary)
        except OSError:
            pass


def _read_entries(session: str | None = None) -> "list[dict]":
    """Every readable line. A half-written one is skipped, not repaired.

    With *session*, a line that does not carry that conversation's key is skipped
    before it is parsed: a reply's boundary runs on every turn, and parsing every
    other conversation's lines to discard them was most of its cost. The key is
    matched as `_append` writes it, and the parsed line is checked again.
    """
    marker = (
        None
        if session is None
        else f'"session": {json.dumps(session, ensure_ascii=False)}'
    )
    entries: list[dict] = []
    try:
        with open(surface_path(), encoding="utf-8") as f:
            for line in f:
                if marker is not None and marker not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and (
                    session is None or entry.get("session") == session
                ):
                    entries.append(entry)
    except OSError:
        return []
    return entries
