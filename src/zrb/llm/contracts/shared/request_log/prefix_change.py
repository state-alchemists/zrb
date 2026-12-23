"""Where a request stopped repeating the one its conversation sent before it.

A provider caches the leading bytes of a request: instructions, then tool
definitions, then messages (ADR-0042). A follow-up that reads nothing from
cache seconds after the previous request either sent a different beginning —
zrb rewrote a message, the instructions, or the tool list — or sent the same
beginning to a cache that no longer held it. `prompt_hash` cannot tell the two
apart: it digests the whole prompt, so it says that something changed and
never where.

This module keeps the last request each conversation sent and compares the next
one against it, as it went on the wire. The comparison is the row's
`prefix_change`:

- `None` — no earlier request of this conversation was seen in this process.
- `{}` — the earlier request is a strict prefix of this one, under the same
  instructions and tools. A cache miss on such a row is the provider's.
- otherwise the keys that changed: `message` (the index of the first message
  that differs, with `was` and `now` naming its parts and their lengths),
  `model` and `instructions` (`True` when they changed — a provider caches per
  model, so a switch cannot read the earlier request's cache), and `tools_added`,
  `tools_removed`, `tools_changed`, `tools_revealed` (tool names).

Plain objects in, plain data out: nothing here imports pydantic-ai, so the
request log stays cheap to import.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from zrb.llm.contracts.shared.request_log.fingerprint import fingerprint_message

# Conversations remembered at once. A chat holds one, a process with
# sub-agents a handful; the oldest is dropped past this.
_MAX_REMEMBERED = 64

# The fields of a tool definition a provider is sent. Metadata and the
# toolset's bookkeeping are left out: they never reach the wire, and an object
# among them would read as a change on every request.
_TOOL_WIRE_FIELDS = (
    "name",
    "description",
    "parameters_json_schema",
    "strict",
    "kind",
    "defer_loading",
)


@dataclass(frozen=True)
class PromptSignature:
    """What one request sent, reduced to what a comparison needs."""

    model: str
    messages: tuple[bytes, ...]
    shapes: tuple[str, ...]
    instructions: bytes
    tools: Mapping[str, bytes]
    revealed: frozenset[str]


_remembered: OrderedDict[tuple[str, ...], PromptSignature] = OrderedDict()
_remembered_lock = threading.Lock()


def sign_request(
    messages: Sequence[object], parameters: object, model: str = ""
) -> PromptSignature:
    """The signature of a request sending *messages* to *model* under *parameters*."""
    return PromptSignature(
        model=model,
        messages=tuple(fingerprint_message(m) for m in messages),  # type: ignore[arg-type]
        shapes=tuple(_get_shape_text(m) for m in messages),
        instructions=_get_instructions_digest(parameters),
        tools=_get_tool_digests(parameters),
        revealed=frozenset(getattr(parameters, "revealed_tool_names", None) or ()),
    )


def note_request(
    key: tuple[str, ...], signature: PromptSignature
) -> dict[str, object] | None:
    """Compare *signature* with the last one *key* sent, then keep it."""
    with _remembered_lock:
        previous = _remembered.pop(key, None)
        _remembered[key] = signature
        while len(_remembered) > _MAX_REMEMBERED:
            _remembered.popitem(last=False)
    if previous is None:
        return None
    return compare_requests(previous, signature)


def forget_requests() -> None:
    """Drop every remembered request; a test starts from nothing."""
    with _remembered_lock:
        _remembered.clear()


def compare_requests(
    previous: PromptSignature, current: PromptSignature
) -> dict[str, object]:
    """What *current* changed in the beginning *previous* sent."""
    change: dict[str, object] = {}
    index = _get_first_changed_message(previous.messages, current.messages)
    if index is not None:
        change["message"] = index
        change["was"] = _shape_at(previous.shapes, index)
        change["now"] = _shape_at(current.shapes, index)
    if previous.model != current.model:
        change["model"] = True
    if previous.instructions != current.instructions:
        change["instructions"] = True
    _add_names(change, "tools_added", current.tools.keys() - previous.tools.keys())
    _add_names(change, "tools_removed", previous.tools.keys() - current.tools.keys())
    _add_names(
        change,
        "tools_changed",
        (
            name
            for name in previous.tools.keys() & current.tools.keys()
            if previous.tools[name] != current.tools[name]
        ),
    )
    _add_names(change, "tools_revealed", current.revealed - previous.revealed)
    return change


def _get_first_changed_message(
    previous: Sequence[bytes], current: Sequence[bytes]
) -> int | None:
    """The first index where *current* stops repeating *previous*, if any.

    A shorter *current* that repeats all it holds has dropped the rest — a
    compaction — and changes at its own end.
    """
    for index, (was, now) in enumerate(zip(previous, current)):
        if was != now:
            return index
    if len(current) < len(previous):
        return len(current)
    return None


def _shape_at(shapes: Sequence[str], index: int) -> str:
    return shapes[index] if index < len(shapes) else "(none)"


def _add_names(change: dict[str, object], key: str, names: object) -> None:
    found = sorted(names)  # type: ignore[call-overload]
    if found:
        change[key] = found


def _get_shape_text(message: object) -> str:
    """A message's kind and its parts' kinds and lengths, never their text."""
    parts = ", ".join(
        _get_part_text(part) for part in getattr(message, "parts", None) or ()
    )
    return f"{getattr(message, 'kind', '?')}[{parts}]"


def _get_part_text(part: object) -> str:
    kind = str(getattr(part, "part_kind", "?"))
    content = getattr(part, "content", None)
    return f"{kind}:{len(content)}" if isinstance(content, str) else kind


def _get_instructions_digest(parameters: object) -> bytes:
    parts = getattr(parameters, "instruction_parts", None) or ()
    text = json.dumps(
        [
            [str(getattr(part, "name", "") or ""), str(getattr(part, "content", ""))]
            for part in parts
        ],
        ensure_ascii=False,
    )
    return _digest(text)


def _get_tool_digests(parameters: object) -> dict[str, bytes]:
    digests: dict[str, bytes] = {}
    for group in ("function_tools", "output_tools"):
        for tool in getattr(parameters, group, None) or ():
            name = str(getattr(tool, "name", "?"))
            wire = {field: getattr(tool, field, None) for field in _TOOL_WIRE_FIELDS}
            key = name if group == "function_tools" else f"output:{name}"
            digests[key] = _digest(json.dumps(wire, sort_keys=True, default=str))
    return digests


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8")).digest()[:16]
