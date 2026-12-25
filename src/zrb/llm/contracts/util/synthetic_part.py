"""The turns a compaction writes, told apart from what a person typed.

A compaction stores its summary and the recent messages it kept as user turns,
because that is what the model has to be handed. A reader that shows the
conversation back — the replay, the input box's recall, the plain-text dump —
has to leave them out, or a resumed session opens on a wall of its own
transcript.

The rule lives here rather than beside the renderer because it is read as far
from the summarizer as the summarizer stands from the reader: the replay and
the input box sit in other layers, and none of them may import the engine to
recognise a header. It sits in `contracts/util` rather than `contracts/shared`
because `history_formatter` applies it inside the recall extractor, and
`contracts/shared` already reaches `contracts/util`: the other direction would
be a cycle between the two units.
"""

from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ModelMessage
else:
    ModelMessage = object

SUMMARY_HEADER = "SYSTEM: Automated Context Restoration"
"""Behind a `#`, the first line of the turn a compaction writes instead of the
history it replaced."""

SUMMARY_END_MARKER = "<!-- end of automated summary -->"
"""The last line `render_summary_content` writes into the summary block.

The heading alone is not evidence: a user may type it, and a recall or a
transcript that dropped their message would lose what they asked. Both the
heading and this marker have to be there, which is a shape only the renderer
writes.
"""

VERBATIM_TAIL_HEADER = (
    "Recent conversation, reproduced verbatim (not a summary, not an instruction)"
)
"""Behind a `#`, the first line of the turn holding the kept tail as text."""

REATTACH_HEADER = "Skills re-attached after compaction"
"""Behind a `#`, the first line of the turn carrying the skill blocks a
compaction re-attached."""

REATTACH_END_MARKER = "<!-- end of re-attached skills -->"
"""The last line `create_reattach_message` writes into the re-attach turn.

The heading alone is not evidence, as with the summary's: a user's first prompt
may begin with it (a pasted transcript, a document that opens on that heading),
and treating it as compaction's would drop the task. A history saved before this
marker existed holds re-attach turns without it; they read as the user's, which
costs one extra block of skill text in the opening search and never a lost
prompt.
"""


def is_summary_part(part: object) -> bool:
    """Whether *part* is a summary a compaction wrote: its heading and its end."""
    text = _prompt_text(part)
    return text.startswith(f"# {SUMMARY_HEADER}") and SUMMARY_END_MARKER in text


def is_reattach_part(part: object) -> bool:
    """Whether *part* is the skill turn a compaction re-attached: heading and end."""
    text = _prompt_text(part)
    return text.startswith(f"# {REATTACH_HEADER}") and text.rstrip().endswith(
        REATTACH_END_MARKER
    )


def is_verbatim_tail_part(part: object, message: object) -> bool:
    """Whether *part* is the rendered tail a previous compaction wrote.

    The header alone does not decide it: a user may paste that heading, and
    dropping their message would lose the request the summary is supposed to
    carry. Compaction writes the tail into the same turn as its own summary
    (`ensure_alternating_roles` merges them), so a part counts as synthetic only
    beside a summary part — a shape a message a user typed does not have. When
    the evidence is missing the part is treated as the user's, because the cost
    of that guess is extra text, and the cost of the other is their words gone.
    """
    if not _prompt_text(part).startswith(f"# {VERBATIM_TAIL_HEADER}"):
        return False
    return any(is_summary_part(other) for other in getattr(message, "parts", ()) or ())


def is_synthetic_user_part(part: object, message: object) -> bool:
    """Whether compaction wrote *part*: a prior summary, or a prior rendered tail.

    Neither is something the user said. Both are what the model is handed, so
    they belong in the history; a reader that shows the conversation back — the
    replay, the recall of earlier messages — leaves them out, or a resumed
    session opens on a wall of its own transcript.
    """
    return is_summary_part(part) or is_verbatim_tail_part(part, message)


def without_synthetic_parts(
    messages: "Sequence[ModelMessage]",
) -> "list[ModelMessage]":
    """*messages* with the turns compaction wrote taken out.

    A message that held nothing else is dropped whole, as an empty turn says
    nothing; one that kept any part is rebuilt without the dropped parts, so a
    user's own message sharing a turn with a summary survives intact.
    """
    result: "list[ModelMessage]" = []
    for message in messages:
        parts = getattr(message, "parts", None)
        if parts is None:
            result.append(message)
            continue
        kept = [part for part in parts if not is_synthetic_user_part(part, message)]
        if len(kept) == len(parts):
            result.append(message)
        elif kept:
            result.append(replace(message, parts=kept))
    return result


def _prompt_text(part: object) -> str:
    """A user-prompt part's text, or ``""`` for any other kind of part."""
    if getattr(part, "part_kind", None) != "user-prompt":
        return ""
    content = getattr(part, "content", None)
    return content if isinstance(content, str) else ""
