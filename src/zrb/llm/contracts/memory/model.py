"""The shapes a memory entry takes: a fact, a diary entry and a week note.

A fact is one claim about the world, identified by its subject. A diary entry is
one day, identified by its date, and a week note is one ISO week, identified by
its week — the rung between a day and the month nobody writes down. All three
carry a ``claim`` — the single sentence that is rendered into the core or the
recent block, matched by search, and compared on revision — and an optional body
that holds the evidence and is never injected.

Three rules are enforced here rather than by the tools, so the reader, the writer
and the migration agree:

* **The field is bounded, the sentence is not parsed.** ``claim`` is limited to
  160 characters and one line. Splitting a paragraph into "its first sentence"
  has no single answer, so the one-sentence rule stays a rule for the writer and
  never becomes a parser. A writer's one line that runs over is cut by
  ``cut_claim`` and told what was kept; a paragraph is still refused.
* **An id is a subject, not a path.** Kebab-case, 64 characters, no separator:
  a model-supplied id can never name a file outside ``facts/``.
* **A claim is data.** Text carrying a prompt-injection marker is refused at
  write time, because every pinned claim is read back inside a future prompt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

FENCE = "---"


from zrb.llm.contracts.memory.schedule import (  # noqa: F401 -- re-exported
    is_expired,
    is_when_matching,
    normalize_when,
    until_error,
    when_error,
)
from zrb.llm.contracts.memory.scope import (  # noqa: F401 -- re-exported
    GLOBAL_SCOPE,
    normalize_scope,
    scope_ancestors,
    scope_error,
)
from zrb.llm.contracts.memory.validation import (  # noqa: F401 -- re-exported
    BODY_APPEND,
    BODY_MODES,
    BODY_REPLACE,
    DIARY_REASONS,
    KIND_DIARY,
    KIND_FACT,
    KIND_LOOP,
    KIND_MONTH,
    KIND_WEEK,
    KIND_YEAR,
    KINDS,
    LINE_BREAKS,
    MAX_CLAIM_CHARS,
    MAX_CUE_CHARS,
    MAX_FACT_BODY_CHARS,
    MAX_ID_CHARS,
    REASON_DONE,
    REASON_STALE,
    REASON_WRONG,
    REASONS,
    STATUS_ACTIVE,
    STATUS_RETIRED,
    append_past_compaction,
    body_error,
    body_limit,
    body_overflow,
    claim_error,
    compact_at,
    cue_error,
    cut_claim,
    date_error,
    detect_declared_item_count,
    digest_body,
    first_hour,
    handover_error,
    id_error,
    injection_reason,
    is_date_shaped,
    iso_week,
    month_error,
    normalize_names,
    reason_error,
    rewrite_not_compacted,
    rewrite_starts_later,
    week_error,
    week_span,
    year_error,
)

# Field order in the file is fixed: a diff stays readable when a claim is revised.
_FACT_FIELDS = (
    "id",
    "claim",
    "kind",
    "scope",
    "status",
    "pin",
    "tags",
    "cues",
    "closed_set",
    "when",
    "until",
    "applies_when",
    "source",
    "updated",
    "reason",
    "retired_on",
    "retired_by",
)
_DIARY_FIELDS = (
    "id",
    "kind",
    "claim",
    "handover",
    "status",
    "source",
    "updated",
    "reason",
    "retired_on",
)


@dataclass
class Fact:
    """One claim about the world, under a subject id."""

    id: str
    claim: str
    kind: str = KIND_FACT
    scope: str = GLOBAL_SCOPE
    status: str = STATUS_ACTIVE
    pin: bool = False
    tags: tuple[str, ...] = ()
    # The exact names this claim is about, kept beside it so a shortened sentence
    # does not lose them. `closed_set` says the list is exhaustive: a name outside
    # it is excluded, not merely unlisted.
    cues: tuple[str, ...] = ()
    closed_set: bool = False
    when: tuple[str, ...] = ()
    until: str = ""
    applies_when: str = ""
    source: str = ""
    updated: str = ""
    reason: str = ""
    retired_on: str = ""
    # Component that called `forget` (`main_agent`, `hook_agent`, ...),
    # read from ambient state; empty on active or unstamped entries.
    retired_by: str = ""
    body: str = ""

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE

    def to_markdown(self) -> str:
        values = {
            "id": self.id,
            "claim": self.claim,
            "kind": self.kind,
            "scope": normalize_scope(self.scope),
            "status": self.status,
            "pin": "true" if self.pin else "false",
            "tags": ", ".join(self.tags),
            "cues": ", ".join(self.cues),
            "closed_set": "true" if self.closed_set else "false",
            "when": ", ".join(self.when),
            "until": self.until,
            "applies_when": self.applies_when,
            "source": self.source,
            "updated": self.updated,
            "reason": self.reason,
            "retired_on": self.retired_on,
            "retired_by": self.retired_by,
        }
        return _document(_FACT_FIELDS, values, self.body)

    @classmethod
    def from_markdown(cls, text: str) -> "Fact | None":
        front, body = split_document(text)
        fact_id = front.get("id", "").strip()
        claim = front.get("claim", "").strip()
        if not fact_id or not claim:
            return None
        kind = front.get("kind", KIND_FACT).strip() or KIND_FACT
        return cls(
            id=fact_id,
            claim=claim,
            kind=kind if kind in KINDS else KIND_FACT,
            scope=normalize_scope(front.get("scope", GLOBAL_SCOPE)),
            status=front.get("status", STATUS_ACTIVE).strip() or STATUS_ACTIVE,
            pin=front.get("pin", "").strip().lower() == "true",
            tags=_split_tags(front.get("tags", "")),
            cues=_split_names(front.get("cues", "")),
            closed_set=front.get("closed_set", "").strip().lower() == "true",
            when=normalize_when(front.get("when", "")),
            until=front.get("until", "").strip(),
            applies_when=front.get("applies_when", "").strip(),
            source=front.get("source", "").strip(),
            updated=front.get("updated", "").strip(),
            reason=front.get("reason", "").strip(),
            retired_on=front.get("retired_on", "").strip(),
            retired_by=front.get("retired_by", "").strip(),
            body=body,
        )


@dataclass
class Diary:
    """One day, written in the first person. ``claim`` is what the day was."""

    id: str
    claim: str
    handover: str = ""
    handovers: dict[str, str] = field(default_factory=dict)
    status: str = STATUS_ACTIVE
    source: str = ""
    updated: str = ""
    reason: str = ""
    retired_on: str = ""
    body: str = ""

    kind: str = field(default=KIND_DIARY, init=False)

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE

    def handover_for_scope(
        self, active_scope: str = GLOBAL_SCOPE
    ) -> tuple[str, str] | None:
        """Most-specific non-empty ``(scope, text)`` handover for *active_scope*."""
        for ancestor in reversed(scope_ancestors(active_scope)):
            if ancestor in self.handovers and self.handovers[ancestor].strip():
                return ancestor, self.handovers[ancestor].strip()
            if ancestor == GLOBAL_SCOPE and self.handover.strip():
                return GLOBAL_SCOPE, self.handover.strip()
        return None

    def to_markdown(self) -> str:
        values: dict[str, str] = {
            "id": self.id,
            "kind": KIND_DIARY,
            "claim": self.claim,
            "handover": self.handover,
            "status": self.status,
            "source": self.source,
            "updated": self.updated,
            "reason": self.reason,
            "retired_on": self.retired_on,
        }
        extra_keys: list[str] = []
        for scope_key in sorted(self.handovers):
            text = self.handovers[scope_key].strip()
            if not text:
                continue
            norm = normalize_scope(scope_key)
            if norm == GLOBAL_SCOPE:
                if not values["handover"].strip():
                    values["handover"] = text
                continue
            key = f"handover[{norm}]"
            values[key] = text
            extra_keys.append(key)
        return _document((*_DIARY_FIELDS, *extra_keys), values, self.body)

    @classmethod
    def from_markdown(cls, text: str) -> "Diary | None":
        front, body = split_document(text)
        day = front.get("id", "").strip()
        claim = front.get("claim", "").strip()
        if not day or not claim:
            return None
        handovers: dict[str, str] = {}
        for key, value in front.items():
            if key.startswith("handover[") and key.endswith("]") and value.strip():
                norm = normalize_scope(key[len("handover[") : -1])
                handovers[norm] = value.strip()
        return cls(
            id=day,
            claim=claim,
            handover=front.get("handover", "").strip(),
            handovers=handovers,
            status=front.get("status", STATUS_ACTIVE).strip() or STATUS_ACTIVE,
            source=front.get("source", "").strip(),
            updated=front.get("updated", "").strip(),
            reason=front.get("reason", "").strip(),
            retired_on=front.get("retired_on", "").strip(),
            body=body,
        )


_WEEK_FIELDS = (
    "id",
    "kind",
    "claim",
    "status",
    "source",
    "updated",
)


@dataclass
class WeekNote:
    """One ISO week, in the first person. ``claim`` is what the week was.

    A week is the rung between a day and a month: too long for a diary entry,
    too short to be a standing belief. It carries no handover — the state of play
    is the last day's business — and no body of its own, because the day claims it
    was written from stay the evidence.
    """

    id: str
    claim: str
    status: str = STATUS_ACTIVE
    source: str = ""
    updated: str = ""

    kind: str = field(default=KIND_WEEK, init=False)

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE

    def to_markdown(self) -> str:
        values = {
            "id": self.id,
            "kind": KIND_WEEK,
            "claim": self.claim,
            "status": self.status,
            "source": self.source,
            "updated": self.updated,
        }
        return _document(_WEEK_FIELDS, values, "")

    @classmethod
    def from_markdown(cls, text: str) -> "WeekNote | None":
        front, _ = split_document(text)
        week = front.get("id", "").strip()
        claim = front.get("claim", "").strip()
        if not week or not claim:
            return None
        return cls(
            id=week,
            claim=claim,
            status=front.get("status", STATUS_ACTIVE).strip() or STATUS_ACTIVE,
            source=front.get("source", "").strip(),
            updated=front.get("updated", "").strip(),
        )


@dataclass
class MonthNote:
    """One calendar month (``YYYY-MM``) rolled up from its weeks or days."""

    id: str
    claim: str
    status: str = STATUS_ACTIVE
    source: str = ""
    updated: str = ""

    kind: str = field(default=KIND_MONTH, init=False)

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE

    def to_markdown(self) -> str:
        values = {
            "id": self.id,
            "kind": KIND_MONTH,
            "claim": self.claim,
            "status": self.status,
            "source": self.source,
            "updated": self.updated,
        }
        return _document(_WEEK_FIELDS, values, "")

    @classmethod
    def from_markdown(cls, text: str) -> "MonthNote | None":
        front, _ = split_document(text)
        month = front.get("id", "").strip()
        claim = front.get("claim", "").strip()
        if not month or not claim:
            return None
        return cls(
            id=month,
            claim=claim,
            status=front.get("status", STATUS_ACTIVE).strip() or STATUS_ACTIVE,
            source=front.get("source", "").strip(),
            updated=front.get("updated", "").strip(),
        )


@dataclass
class YearNote:
    """One calendar year (``YYYY``) rolled up from its months."""

    id: str
    claim: str
    status: str = STATUS_ACTIVE
    source: str = ""
    updated: str = ""

    kind: str = field(default=KIND_YEAR, init=False)

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE

    def to_markdown(self) -> str:
        values = {
            "id": self.id,
            "kind": KIND_YEAR,
            "claim": self.claim,
            "status": self.status,
            "source": self.source,
            "updated": self.updated,
        }
        return _document(_WEEK_FIELDS, values, "")

    @classmethod
    def from_markdown(cls, text: str) -> "YearNote | None":
        front, _ = split_document(text)
        year = front.get("id", "").strip()
        claim = front.get("claim", "").strip()
        if not year or not claim:
            return None
        return cls(
            id=year,
            claim=claim,
            status=front.get("status", STATUS_ACTIVE).strip() or STATUS_ACTIVE,
            source=front.get("source", "").strip(),
            updated=front.get("updated", "").strip(),
        )


def format_stamp(moment: datetime | None = None) -> str:
    """A naive local ISO stamp, seconds of precision, as the files store it."""
    return (moment or datetime.now()).replace(microsecond=0).isoformat()


def parse_stamp(value: str) -> datetime | None:
    """*value* as naive local time, or ``None`` when it is not a stamp."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if moment.tzinfo is None:
        return moment
    return moment.astimezone().replace(tzinfo=None)


def split_document(text: str) -> tuple[dict[str, str], str]:
    """``(frontmatter, body)`` of *text*.

    A document with no frontmatter reads as ``({}, text)``: a hand-written page
    in the store is evidence someone may have meant to keep, not an error.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != FENCE:
        return {}, text
    for end in range(1, len(lines)):
        if lines[end].strip() == FENCE:
            return _read_fields(lines[1:end]), "\n".join(lines[end + 1 :]).strip()
    return {}, text


def _read_fields(lines: list[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in lines:
        key, separator, value = line.partition(":")
        if not separator:
            continue
        fields[key.strip()] = value.strip()
    return fields


def _split_tags(value: str) -> tuple[str, ...]:
    return tuple(tag.strip() for tag in value.split(",") if tag.strip())


def _split_names(value: str) -> tuple[str, ...]:
    """A comma-separated field of exact names, without repeats."""
    return normalize_names(value.split(","))


def _document(order: tuple[str, ...], values: dict[str, str], body: str) -> str:
    """The file: frontmatter in *order*, then the body, with one trailing newline.

    Empty values are written rather than omitted, so a reader never has to tell
    "absent" from "empty" and a revision's diff shows the field that stopped
    applying as a line that changed.
    """
    lines = [FENCE]
    for key in order:
        value = values.get(key, "")
        # A field is written as one line and read back that way, so a break
        # inside a value ends the field and starts another: the value keeps its
        # first line and whatever follows the break becomes a field of its own.
        # The caller's check names the field for the model; this is the writer
        # refusing to make a file no reader can parse, for any field at all.
        if any(line_break in value for line_break in LINE_BREAKS):
            raise ValueError(
                f"The {key} field cannot hold a line break: it is written as one "
                "frontmatter line, and a break would end that line and start a "
                "field of the file's own."
            )
        lines.append(f"{key}: {value}".rstrip())
    lines.append(FENCE)
    if body.strip():
        lines.extend(("", body.strip()))
    return "\n".join(lines) + "\n"
