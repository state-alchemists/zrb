"""A session's receipt: what a conversation's turns were, distilled onto one page.

The receipt is what `memory_review_queue.py` writes: one page per conversation,
Markdown under `journal/sessions/`, kept owner-only and gitignored (pruned by
retention rather than baked into git history), so what a session did survives
the process that ran it and reads like every other page without retaining raw
conversation lines forever. One receipt is one conversation; its body is one
section per completed turn, and a section is three lines at most — what the
person last asked, what the agent last said, and which tools ran — because
everything longer is the transcript's job, and the history keeps that.

**No tool-call arguments and no tool-call results are written here**, and common
secret shapes (tokens, passwords, API keys, bearer credentials) are redacted
before text reaches disk. A receipt names the tool and counts its outcomes, and
nothing else about the call leaves the process.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from zrb.llm.contracts.memory import paths
from zrb.llm.contracts.memory.model import FENCE, LINE_BREAKS, split_document

STATUS_PENDING = "pending"
STATUS_CONSOLIDATED = "consolidated"
STATUSES = (STATUS_PENDING, STATUS_CONSOLIDATED)

# A section's own review state. The page's `status` says whether the receipt still
# owes a review; these say which turn it is owed for, because a receipt is
# reviewed a batch at a time and one turn's claim is not its neighbour's.
STATUS_REVIEWED = "reviewed"
STATUS_DROPPED = "dropped"
SECTION_STATUSES = (STATUS_PENDING, STATUS_REVIEWED, STATUS_DROPPED)

# The longest one distilled line may run. A first line can be a pasted stack
# trace or a whole paragraph, and both the reviewer reading it and a human
# scanning the page lose from a longer one.
MAX_RECEIPT_LINE_CHARS = 200

_RECEIPT_FIELDS = (
    "id",
    "session",
    "date",
    "status",
    "waiting",
    "owner",
    "name",
    "cwd",
)

_SECTION = "## "
_SECTION_EMPTY = "##"
_UNDATED_HEADING = "(undated)"
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BULLET = "- "
_EN_DASH = "\u2013"
_BULLETS = ("user", "agent", "tools")
_STATE_BULLETS = ("status", "claim", "attempts")
_ELLIPSIS = "\u2026"
_REDACTED = "[REDACTED]"

# Well-known token formats redacted anywhere in a distilled receipt line.
_LITERAL_SECRET_RE = re.compile(
    r"(?:"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|sk-[A-Za-z0-9_-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{16,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{20,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r")"
)

# Authorization-style `Bearer <value>` / `Basic <value>`.
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+([A-Za-z0-9._~+/=-]{6,})")

# Explicit `key=value` / `key: value` secret assignments.
_KV_SECRET_RE = re.compile(
    r"(?i)\b([A-Za-z0-9_.-]*(?:token|secret|password|passwd|pwd|"
    r"api[_-]?key|access[_-]?key|auth[_-]?key|private[_-]?key|"
    r"credential)[A-Za-z0-9_.-]*)\s*([=:])\s*"
    r'(?:"([^"\n]+)"|\'([^\'\n]+)\'|([^\s,;\'"`]+))'
)

# Prose secret phrases such as `deploy with token hunter2` or `password is s3cr3t`.
_PROSE_SECRET_RE = re.compile(
    r"(?i)\b(token|secret|password|passwd|api[_-]?key|access[_-]?key|"
    r"private[_-]?key)(\s+(?:is\s+)?)"
    r'(?:"([^"\n]+)"|\'([^\'\n]+)\'|([^\s,;\'"`]+))'
)

_HARMLESS_PROSE_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "at",
        "auth",
        "authentication",
        "bucket",
        "budget",
        "check",
        "checks",
        "count",
        "counts",
        "field",
        "fields",
        "file",
        "files",
        "for",
        "format",
        "from",
        "header",
        "headers",
        "in",
        "is",
        "leak",
        "leaks",
        "length",
        "limit",
        "limits",
        "manager",
        "of",
        "on",
        "or",
        "policy",
        "refresh",
        "rotation",
        "size",
        "store",
        "the",
        "to",
        "usage",
        "was",
        "were",
        "window",
        "with",
    }
)


def _replace_kv_secret(match: re.Match[str]) -> str:
    key, sep = match.group(1), match.group(2)
    if match.group(3) is not None:
        return f'{key}{sep}"{_REDACTED}"'
    if match.group(4) is not None:
        return f"{key}{sep}'{_REDACTED}'"
    return f"{key}{sep}{_REDACTED}"


def _replace_prose_secret(match: re.Match[str]) -> str:
    word, gap = match.group(1), match.group(2)
    if match.group(3) is not None:
        return f'{word}{gap}"{_REDACTED}"'
    if match.group(4) is not None:
        return f"{word}{gap}'{_REDACTED}'"
    value = match.group(5) or ""
    if value.lower().rstrip(".:!?") in _HARMLESS_PROSE_WORDS:
        return match.group(0)
    return f"{word}{gap}{_REDACTED}"


def redact_secrets(text: str) -> str:
    """Replace common secret values in *text* with ``[REDACTED]``."""
    redacted = _LITERAL_SECRET_RE.sub(_REDACTED, text)
    redacted = _AUTH_SCHEME_RE.sub(rf"\1 {_REDACTED}", redacted)
    redacted = _KV_SECRET_RE.sub(_replace_kv_secret, redacted)
    return _PROSE_SECRET_RE.sub(_replace_prose_secret, redacted)


def clip_line(text: str) -> str:
    """*text* redacted and flattened to one line, at most `MAX_RECEIPT_LINE_CHARS` long.

    The cut is marked rather than silent: a reader who sees the mark knows the
    turn said more, and one who does not knows it said no more.
    """
    line = redact_secrets(" ".join(text.split()))
    if len(line) <= MAX_RECEIPT_LINE_CHARS:
        return line
    return line[: MAX_RECEIPT_LINE_CHARS - 1].rstrip() + _ELLIPSIS


def first_line(text: str) -> str:
    """The first line of *text* that holds something, clipped by `clip_line`."""
    for raw in text.splitlines():
        line = raw.strip()
        if line:
            return clip_line(line)
    return ""


def clock(stamp: str | None) -> str:
    """An ISO timestamp read as `HH:MM`, or "" when it is not one."""
    if not stamp:
        return ""
    try:
        return datetime.fromisoformat(stamp).strftime("%H:%M")
    except ValueError:
        return ""


@dataclass
class TurnSection:
    """One turn, distilled: when it ran, one line for each of its voices, and its review.

    ``date`` is the section's own day, not the page's. A conversation that runs
    past midnight leaves a section of each day on one page, and a review that read
    the page's day for both would date the earlier turn by the later one — and
    then batch two days together.

    ``status``, ``claim`` and ``attempts`` are the turn's, because a receipt is
    reviewed a batch at a time. One page-level claim made a turn queued after a
    review look claimed by that review, so it was never read again.
    """

    date: str = ""
    start: str = ""
    end: str = ""
    id: str = ""
    status: str = STATUS_PENDING
    claim: str = ""
    attempts: int = 0
    user: str = ""
    agent: str = ""
    tools: str = ""

    @property
    def heading(self) -> str:
        """``YYYY-MM-DD HH:MM–HH:MM``, or whichever halves the turn was given."""
        if self.start and self.end:
            span = f"{self.start}{_EN_DASH}{self.end}"
        elif self.end:
            span = f"{_EN_DASH}{self.end}"
        else:
            span = self.start
        return f"{self.date} {span}".strip()

    def to_content(self) -> str:
        """The turn without its review state: what it did, and nothing about the review.

        This is what a review is handed, and what names a turn: a section whose
        claim or attempt count changed is still the same turn, so its name and its
        text must not move with its state.
        """
        head = self.heading or _UNDATED_HEADING
        lines = [f"{_SECTION}{head}"]
        lines.extend(
            f"{_BULLET}{name}: {getattr(self, name)}"
            for name in _BULLETS
            if getattr(self, name)
        )
        return "\n".join(lines)

    def to_markdown(self) -> str:
        """The turn as the page holds it: content, then where its review stands."""
        lines = [self.to_content()]
        if self.id:
            lines.append(f"{_BULLET}id: {self.id}")
        lines.append(f"{_BULLET}status: {self.status}")
        if self.claim:
            lines.append(f"{_BULLET}claim: {self.claim}")
        if self.attempts:
            lines.append(f"{_BULLET}attempts: {self.attempts}")
        return "\n".join(lines)

    @classmethod
    def from_markdown(cls, text: str) -> "TurnSection | None":
        """The section *text* holds, or `None` when it is not one."""
        lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
        if not lines or not _is_section_line(lines[0]):
            return None
        raw_head = lines[0][len(_SECTION_EMPTY) :].strip()
        day, span = _split_heading(raw_head)
        start, _, end = span.partition(_EN_DASH)
        section = cls(date=day, start=start.strip(), end=end.strip())
        for line in lines[1:]:
            if not line.startswith(_BULLET):
                continue
            name, _, value = line[len(_BULLET) :].partition(":")
            _apply_section_bullet(section, name.strip(), value.strip())
        return section


def _is_section_line(line: str) -> bool:
    return line == _SECTION_EMPTY or line.startswith(_SECTION)


def _apply_section_bullet(section: TurnSection, name: str, value: str) -> None:
    if name in _BULLETS:
        setattr(section, name, value)
    elif name == "id":
        section.id = value
    elif name == "status" and value in SECTION_STATUSES:
        section.status = value
    elif name == "claim":
        section.claim = value
    elif name == "attempts":
        section.attempts = _as_int(value)


def _split_heading(head: str) -> tuple[str, str]:
    """``YYYY-MM-DD HH:MM–HH:MM`` as its day and its span.

    Handles empty or ``(undated)`` headings, date-only headings
    (``YYYY-MM-DD``), clock-only headings (``HH:MM–HH:MM`` or ``–HH:MM``), and
    full headings.
    """
    if not head or head == _UNDATED_HEADING:
        return "", ""
    day, _, span = head.partition(" ")
    if not span:
        if _ISO_DATE_RE.match(head):
            return head, ""
        return "", head
    return day, span


@dataclass
class SessionReceipt:
    """One conversation's receipt: the identity, the state, and its turns.

    ``id`` and ``session`` both hold the hashed key. The raw key is never
    written — the page outlives the conversation and must be readable without
    it — and the file's stem is that same hash, so identity is the file name.

    ``owner`` names the process running the conversation, kept apart from a
    section's `claim`: the owner stops another session replaying a conversation
    that is still going, and a claim stops two reviews reading one section at once.

    ``waiting`` is how many sections still owe a review. A reviewed section stays
    on the page — the receipt is the session's record — so each section carries
    its own status, and this count is what a reader scanning the page sees first.
    """

    id: str
    session: str
    date: str = ""
    status: str = STATUS_PENDING
    waiting: int = 0
    owner: str = ""
    name: str = ""
    cwd: str = ""
    turns: list[TurnSection] = field(default_factory=list)

    @property
    def is_pending(self) -> bool:
        return self.status == STATUS_PENDING

    def to_markdown(self) -> str:
        values = {
            "id": self.id,
            "session": self.session,
            "date": self.date,
            "status": self.status,
            "waiting": str(self.waiting),
            "owner": self.owner,
            "name": self.name,
            "cwd": self.cwd,
        }
        body = "\n\n".join(section.to_markdown() for section in self.turns)
        return _document(values, body)

    @classmethod
    def from_markdown(cls, text: str) -> "SessionReceipt | None":
        """The receipt *text* holds, or `None` when it names no conversation.

        A page without both halves of the identity is not a receipt: a hand-made
        file in `journal/sessions/` is left alone rather than read as an empty
        queue, which is what keeps a corrupt page from being overwritten.
        """
        front, body = split_document(text)
        receipt_id = front.get("id", "").strip()
        session = front.get("session", "").strip()
        if not receipt_id or not session:
            return None
        status = front.get("status", STATUS_PENDING).strip() or STATUS_PENDING
        return cls(
            id=receipt_id,
            session=session,
            date=front.get("date", "").strip(),
            status=status if status in STATUSES else STATUS_PENDING,
            waiting=_as_int(front.get("waiting", "")),
            owner=front.get("owner", "").strip(),
            name=front.get("name", "").strip(),
            cwd=front.get("cwd", "").strip(),
            turns=_split_sections(body),
        )


def build_receipt(
    key: str,
    turns: "list[TurnSection]",
    name: str = "",
    cwd: str = "",
    date: str = "",
) -> SessionReceipt:
    """The receipt conversation *key*'s *turns* make, filed under its hash."""
    stem = paths.receipt_stem(key)
    return SessionReceipt(
        id=stem, session=stem, date=date, name=name, cwd=cwd, turns=list(turns)
    )


def _split_sections(body: str) -> list[TurnSection]:
    """The turn sections *body* holds, in file order."""
    chunks: list[list[str]] = []
    for line in body.splitlines():
        if _is_section_line(line.strip()):
            chunks.append([line])
        elif chunks:
            chunks[-1].append(line)
    sections = (TurnSection.from_markdown("\n".join(chunk)) for chunk in chunks)
    return [section for section in sections if section is not None]


def _document(values: dict[str, str], body: str) -> str:
    """The page: frontmatter in `_RECEIPT_FIELDS` order, then the body.

    Every field is written, empty or not, so a diff shows the state that stopped
    applying as a line that changed. A value is flattened to one line rather
    than refused: these are machine values beside a turn that already happened,
    and a name holding a break must not cost the turn its receipt.
    """
    lines = [FENCE]
    lines.extend(f"{key}: {_one_line(values.get(key, ''))}" for key in _RECEIPT_FIELDS)
    lines.append(FENCE)
    return "\n".join(lines) + "\n" + (body.strip() + "\n" if body.strip() else "")


def _one_line(value: str) -> str:
    for line_break in LINE_BREAKS:
        value = value.replace(line_break, " ")
    return value


def _as_int(value: str) -> int:
    try:
        return int(value.strip())
    except (TypeError, ValueError):
        return 0
