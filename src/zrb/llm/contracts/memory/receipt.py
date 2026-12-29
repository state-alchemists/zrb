"""A session's receipt: what a conversation's turns were, distilled onto one page.

The receipt replaced the machine-only queue file (`memory_review_queue.py`). It
is Markdown under `journal/sessions/`, committed with the rest of the store, so
what a session did survives the process that ran it and reads like every other
page. One receipt is one conversation; its body is one section per completed
turn, and a section is three lines at most — what the person last asked, what
the agent last said, and which tools ran — because everything longer is the
transcript's job, and the history keeps that.

**No tool-call arguments and no tool-call results are written here.** A
transcript's returns are where secrets, tokens and machine output arrive, and a
store is committed and read back into a prompt; a receipt names the tool and
counts its outcomes, and nothing else about the call leaves the process.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from zrb.llm.contracts.memory import paths
from zrb.llm.contracts.memory.model import FENCE, LINE_BREAKS, split_document

STATUS_PENDING = "pending"
STATUS_CONSOLIDATED = "consolidated"
STATUSES = (STATUS_PENDING, STATUS_CONSOLIDATED)

# The longest one distilled line may run. A first line can be a pasted stack
# trace or a whole paragraph, and both the reviewer reading it and a human
# scanning the page lose from a longer one.
MAX_RECEIPT_LINE_CHARS = 200

# The order the frontmatter is written in: identity, state, then where it ran.
_RECEIPT_FIELDS = (
    "id",
    "session",
    "date",
    "status",
    "waiting",
    "attempts",
    "owner",
    "claim",
    "name",
    "cwd",
)

_SECTION = "## "
_BULLET = "- "
_EN_DASH = "\u2013"
_BULLETS = ("user", "agent", "tools")
_ELLIPSIS = "\u2026"


def clip_line(text: str) -> str:
    """*text* flattened to one line, at most `MAX_RECEIPT_LINE_CHARS` long.

    The cut is marked rather than silent: a reader who sees the mark knows the
    turn said more, and one who does not knows it said no more.
    """
    line = " ".join(text.split())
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
    """One turn, distilled: when it ran, and one line for each of its voices."""

    start: str = ""
    end: str = ""
    user: str = ""
    agent: str = ""
    tools: str = ""

    @property
    def heading(self) -> str:
        """``HH:MM–HH:MM``, or the one clock the turn was given."""
        if self.start and self.end:
            return f"{self.start}{_EN_DASH}{self.end}"
        return self.start or self.end

    def to_markdown(self) -> str:
        lines = [f"{_SECTION}{self.heading}"]
        lines.extend(
            f"{_BULLET}{name}: {getattr(self, name)}"
            for name in _BULLETS
            if getattr(self, name)
        )
        return "\n".join(lines)

    @classmethod
    def from_markdown(cls, text: str) -> "TurnSection | None":
        """The section *text* holds, or `None` when it is not one."""
        lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
        if not lines or not lines[0].startswith(_SECTION):
            return None
        start, _, end = lines[0][len(_SECTION) :].strip().partition(_EN_DASH)
        section = cls(start=start.strip(), end=end.strip())
        for line in lines[1:]:
            name, _, value = line[len(_BULLET) :].partition(":")
            if line.startswith(_BULLET) and name.strip() in _BULLETS:
                setattr(section, name.strip(), value.strip())
        return section


@dataclass
class SessionReceipt:
    """One conversation's receipt: the identity, the state, and its turns.

    ``id`` and ``session`` both hold the hashed key. The raw key is never
    written — the page outlives the conversation and must be readable without
    it — and the file's stem is that same hash, so identity is the file name.

    ``owner`` names the process running the conversation and ``claim`` the
    review holding the page, kept apart because the queue kept them apart: the
    owner stops another session replaying a conversation that is still going,
    and the claim stops two reviews reading one page at once.

    ``waiting`` is how many of the trailing sections still wait for a review.
    A reviewed section stays on the page — the receipt is the session's record —
    so the count is what tells a reader which sections are still owed one.
    """

    id: str
    session: str
    date: str = ""
    status: str = STATUS_PENDING
    waiting: int = 0
    attempts: int = 0
    owner: str = ""
    claim: str = ""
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
            "attempts": str(self.attempts),
            "owner": self.owner,
            "claim": self.claim,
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
            attempts=_as_int(front.get("attempts", "")),
            owner=front.get("owner", "").strip(),
            claim=front.get("claim", "").strip(),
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
        if line.startswith(_SECTION):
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
