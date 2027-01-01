"""The turns a compaction writes, told apart from what a person typed.

A compaction stores its summary, the recent messages it kept, the marker before
its re-appended opening and the skills it re-attached as user turns, because
that is what the model has to be handed. A reader that shows the conversation
back — the replay, the input box's recall, the plain-text dump — and the next
compaction, which must find the session's first genuine prompt, have to leave
them out.

Which parts those are is recorded, not guessed. Whoever writes one registers it
in the metadata of the `ModelRequest` that holds it (`PROVENANCE_KEY`): a map
from a digest of the part's text to its kind. pydantic-ai never sends metadata
to the model, `ModelMessagesTypeAdapter` stores it, and every rebuild of a
request here keeps it. A digest rather than a position, because parts are merged
into one request (`ensure_alternating_roles`), dropped, and re-sorted, and a
position would then name the wrong part. The text a person types is never in the
map, however much it looks like a summary.

A history saved before this existed has no map, and its synthetic parts are
only recognisable by their text. `adopt_legacy_provenance` reads that text once,
when such a file is loaded, and writes the answer into the same map; nothing
else in the tree sniffs text. Every saved file carries a mark on its first
request (`stamp_serialized_provenance`), so a history written by this version is
never read that way, whatever its users pasted.

The rule lives here rather than beside the renderer because it is read as far
from the summarizer as the summarizer stands from the reader: the replay and
the input box sit in other layers, and none of them may import the engine to
recognise a header. It sits in `contracts/util` rather than `contracts/shared`
because `history_formatter` applies it inside the recall extractor, and
`contracts/shared` already reaches `contracts/util`: the other direction would
be a cycle between the two units.
"""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ModelMessage, ModelRequest
else:
    ModelMessage = object

_Message = TypeVar("_Message", bound="ModelMessage")

PROVENANCE_KEY = "zrb_synthetic"
"""The `ModelRequest.metadata` key holding the request's provenance map.

Present on a request (even empty) means the request was written by a zrb that
records provenance; the map is `{digest of a part's text: kind}`. Metadata
written by pydantic-ai lives under its own reserved key and is left alone.
"""

KIND_SUMMARY = "summary"
"""The summary block a compaction wrote instead of the history it replaced."""

KIND_VERBATIM_TAIL = "verbatim_tail"
"""The kept recent messages, rendered to text by a compaction."""

KIND_REATTACH = "reattach"
"""The skill blocks a compaction re-attached."""

KIND_OPENING_MARKER = "opening_marker"
"""The historical label a compaction writes before the re-appended opening."""

SUMMARY_HEADER = "SYSTEM: Automated Context Restoration"
"""Behind a `#`, the first line of the turn a compaction writes instead of the
history it replaced."""

SUMMARY_END_MARKER = "<!-- end of automated summary -->"
"""The last line `render_summary_content` writes into the summary block.

It tells the model where the derived data ends. It is also half of the shape a
history saved before provenance was recorded is recognised by (see
`adopt_legacy_provenance`); a current history is never read through it.
"""

VERBATIM_TAIL_HEADER = (
    "Recent conversation, reproduced verbatim (not a summary, not an instruction)"
)
"""Behind a `#`, the first line of the turn holding the kept tail as text."""

REATTACH_HEADER = "Skills re-attached after compaction"
"""Behind a `#`, the first line of the turn carrying the skill blocks a
compaction re-attached."""

OPENING_MARKER = (
    "# Original request (historical; kept for the goal, not the current turn)"
)
"""The line a compaction places before the re-appended opening prompt.

The opening is the session's first prompt, not the turn that just arrived. The
label tells the reader which one it is, so an old request is not answered again
after a compaction.
"""


def create_synthetic_request(content: str, kind: str) -> "ModelRequest":
    """A user turn carrying *content* that zrb wrote, registered as *kind*.

    The one way a compaction creates a part it will later have to recognise.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, UserPromptPart

    return ModelRequest(
        parts=[UserPromptPart(content=content)],
        metadata={PROVENANCE_KEY: {_digest(content): kind}},
    )


def synthetic_kind(part: object, message: object) -> str | None:
    """The kind *message* registered *part* as, or ``None`` for a genuine part."""
    registered = _provenance(message)
    if not registered:
        return None
    text = _prompt_text(part)
    return registered.get(_digest(text)) if text else None


def is_summary_part(part: object, message: object) -> bool:
    """Whether *part* is a summary a compaction wrote."""
    return synthetic_kind(part, message) == KIND_SUMMARY


def is_reattach_part(part: object, message: object) -> bool:
    """Whether *part* is the skill turn a compaction re-attached."""
    return synthetic_kind(part, message) == KIND_REATTACH


def is_verbatim_tail_part(part: object, message: object) -> bool:
    """Whether *part* is the rendered tail a compaction wrote."""
    return synthetic_kind(part, message) == KIND_VERBATIM_TAIL


def is_opening_marker_part(part: object, message: object) -> bool:
    """Whether *part* is the historical label before a re-appended opening.

    The label's text is fixed, so a user can type it too. Only the first part
    with that text is the label; an identical part after it is the user's.
    """
    if synthetic_kind(part, message) != KIND_OPENING_MARKER:
        return False
    text = _prompt_text(part)
    if not text:
        return False
    for candidate in getattr(message, "parts", ()):
        if _prompt_text(candidate) == text:
            return candidate is part
    return False


def is_synthetic_user_part(part: object, message: object) -> bool:
    """Whether compaction wrote *part* as history: a summary, a marker or a tail.

    None is something the user said. All are what the model is handed, so they
    belong in the history; a reader that shows the conversation back — the
    replay, the recall of earlier messages — leaves them out, or a resumed
    session opens on a wall of its own transcript. The re-attached skill turn is
    separate (`is_reattach_part`): it is instructions the user did activate.
    """
    kind = synthetic_kind(part, message)
    if kind == KIND_OPENING_MARKER:
        return is_opening_marker_part(part, message)
    return kind in (KIND_SUMMARY, KIND_VERBATIM_TAIL)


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
        kept = []
        dropped_opening_markers: set[str] = set()
        for part in parts:
            if is_synthetic_user_part(part, message):
                if synthetic_kind(part, message) == KIND_OPENING_MARKER:
                    text = _prompt_text(part)
                    if text:
                        dropped_opening_markers.add(_digest(text))
            else:
                kept.append(part)
        if len(kept) == len(parts):
            result.append(message)
        elif kept:
            rebuilt = replace_message_parts(message, kept)
            if dropped_opening_markers:
                rebuilt = _without_opening_marker_provenance(
                    rebuilt, dropped_opening_markers
                )
            result.append(rebuilt)
    return result


def _without_opening_marker_provenance(
    message: _Message, digests: set[str]
) -> _Message:
    """Drop consumed `KIND_OPENING_MARKER` provenance so a duplicate user prompt stays genuine."""
    registered = _provenance(message)
    if not registered:
        return message
    updated = {
        digest: kind
        for digest, kind in registered.items()
        if not (digest in digests and kind == KIND_OPENING_MARKER)
    }
    if updated == registered:
        return message
    return replace(
        message,
        metadata={**(message.metadata or {}), PROVENANCE_KEY: updated},
    )


def merge_message_parts(first: _Message, second: "ModelMessage") -> _Message:
    """*first* with the parts of *second* after its own, and both provenance maps.

    How consecutive same-role messages become one turn. `replace` alone would
    keep *first*'s metadata, and the parts that came from *second* would turn
    into genuine ones.
    """
    return replace(
        first,
        parts=[*first.parts, *second.parts],
        metadata=_merged_metadata(first, second),
    )


def replace_message_parts(message: _Message, parts: Sequence[object]) -> _Message:
    """*message* holding *parts*, its provenance map cut to the parts that remain.

    A registered part that is gone must not leave its digest behind: the entry
    would mark the same text as synthetic if it were ever written again.
    """
    registered = _provenance(message)
    if registered is None:
        return replace(message, parts=list(parts))
    present = {_digest(text) for text in map(_prompt_text, parts) if text}
    kept = {digest: kind for digest, kind in registered.items() if digest in present}
    return replace(
        message,
        parts=list(parts),
        metadata={**(message.metadata or {}), PROVENANCE_KEY: kept},
    )


def adopt_legacy_provenance(messages: "list[ModelMessage]") -> "list[ModelMessage]":
    """*messages* as loaded from a file, registering what an older zrb wrote.

    A file written before provenance was recorded has no map, so the synthetic
    parts in it can only be told by their shape: the summary by its heading and
    end marker, the rendered tail by its heading beside a summary, the
    re-attached skills by their heading. This reads that shape once and writes
    the answer into the map, which is the only place text decides anything.

    A history whose first request already carries a map is returned as it is.
    Every file this version saves does, and for such a file a part that merely
    resembles a summary is something a user typed.
    """
    first = next((i for i, m in enumerate(messages) if _is_request(m)), None)
    if first is None or _provenance(messages[first]) is not None:
        return messages
    result = list(messages)
    for index, message in enumerate(messages):
        if not _is_request(message):
            continue
        registered = _legacy_provenance(message)
        if registered or index == first:
            result[index] = replace(
                message,
                metadata={**(message.metadata or {}), PROVENANCE_KEY: registered},
            )
    return result


def stamp_serialized_provenance(serialized: "list[object]") -> "list[object]":
    """*serialized* messages, the first request marked as written by this version.

    The mark is what keeps `adopt_legacy_provenance` from reading a current file
    as a legacy one: a history that has not been compacted yet has no entries to
    register, and without the mark a user's pasted text would be taken for them
    the first time it is reloaded.
    """
    for index, message in enumerate(serialized):
        if not isinstance(message, dict) or message.get("kind") != "request":
            continue
        metadata = message.get("metadata") or {}
        if PROVENANCE_KEY in metadata:
            break
        stamped = {**message, "metadata": {**metadata, PROVENANCE_KEY: {}}}
        return [*serialized[:index], stamped, *serialized[index + 1 :]]
    return serialized


def _legacy_provenance(message: "ModelMessage") -> dict[str, str]:
    """The digest-to-kind map for the parts of *message* an older zrb wrote."""
    texts = [text for text in map(_prompt_text, message.parts) if text]
    summaries = [text for text in texts if _has_summary_shape(text)]
    registered: dict[str, str] = {}
    for text in texts:
        if text in summaries:
            registered[_digest(text)] = KIND_SUMMARY
        elif text.startswith(f"# {VERBATIM_TAIL_HEADER}") and summaries:
            registered[_digest(text)] = KIND_VERBATIM_TAIL
        elif text.startswith(f"# {REATTACH_HEADER}"):
            registered[_digest(text)] = KIND_REATTACH
    return registered


def _has_summary_shape(text: str) -> bool:
    """Whether *text* opens with the summary heading and holds its end marker."""
    return text.startswith(f"# {SUMMARY_HEADER}") and SUMMARY_END_MARKER in text


def _merged_metadata(
    first: "ModelMessage", second: "ModelMessage"
) -> "dict[str, object] | None":
    """*first*'s metadata with the provenance of *second* added to its own."""
    registered_first = _provenance(first)
    registered_second = _provenance(second)
    if registered_first is None and registered_second is None:
        return getattr(first, "metadata", None)
    return {
        **(getattr(first, "metadata", None) or {}),
        PROVENANCE_KEY: {**(registered_first or {}), **(registered_second or {})},
    }


def _provenance(message: object) -> "dict[str, str] | None":
    """The provenance map *message* carries, or ``None`` when it has none."""
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, Mapping):
        return None
    registered = metadata.get(PROVENANCE_KEY)
    return dict(registered) if isinstance(registered, Mapping) else None


def _is_request(message: object) -> bool:
    return getattr(message, "kind", None) == "request"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _prompt_text(part: object) -> str:
    """A user-prompt part's text, or ``""`` for any other kind of part."""
    if getattr(part, "part_kind", None) != "user-prompt":
        return ""
    content = getattr(part, "content", None)
    return content if isinstance(content, str) else ""
