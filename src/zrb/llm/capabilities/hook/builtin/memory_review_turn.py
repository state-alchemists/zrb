"""Distilling a completed turn into the receipt section the reviewer reads.

A section holds three lines at most: the real user prompt (`<live-context>`
stripped, system nudges and tool returns skipped), the last thing the agent said,
and the tools that ran. Nothing is copied from a tool call but its name, and
nothing at all from a tool's return: the store is read back into a prompt.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from zrb.llm.capabilities.hook.builtin.memory_review_queue import PendingTurn
from zrb.llm.contracts.memory.receipt import TurnSection, clock, first_line
from zrb.llm.contracts.shared.input_source import INPUT_CHANNEL_KEY, is_user_request
from zrb.llm.contracts.util.live_context_block import split_live_context

# A sensing plugin's nudge carries this explicit marker; unlike `[SYSTEM ...]`,
# it never collides with something a person would type.
_NUDGE_NOTE_RE = re.compile(r"\s*\[[^\]\n]*not typed by the user[^\]\n]*\]")

# Matches `finish_nudge_request._SYSTEM_NOTE_RE`. Used only to prefer a typed
# part when one sits beside a note in the same request, never to discard a
# user's sole prompt.
_SYSTEM_NOTE_RE = re.compile(
    r"\s*(?:\[SYSTEM[\] ]|\[[^\]\n]*not typed by the user[^\]\n]*\])"
)


def distill_turn(
    messages: list,
    started_at: str | None,
    ended_at: str | None,
    *,
    from_history: bool = False,
) -> PendingTurn:
    """One turn as a receipt may hold it: its span, and three lines at most."""
    user_text = (
        extract_user_prompt_from_history(messages)
        if from_history
        else extract_user_prompt_from_turn(messages)
    )
    section = TurnSection(
        date=(ended_at or started_at or "")[:10],
        start=clock(started_at),
        end=clock(ended_at),
        user=first_line(user_text),
        agent=first_line(last_part_text(messages, "text")),
        tools=describe_tools(messages),
    )
    return PendingTurn(section=section, started_at=started_at, ended_at=ended_at)


def extract_user_prompt_from_turn(messages: Sequence[object]) -> str:
    """The newest user-steered prompt in *messages*, else its opening user prompt."""
    for message in reversed(messages):
        if is_user_request(message):
            text = _user_prompt_in_message(message, allow_nudge=True)
            if text:
                return text
    for message in messages:
        if _is_unattended_request(message) or _is_tool_return_request(message):
            continue
        text = _user_prompt_in_message(message, allow_nudge=False)
        if text:
            return text
    return ""


def extract_user_prompt_from_history(messages: Sequence[object]) -> str:
    """The newest user prompt in a multi-turn *messages* history."""
    for message in reversed(messages):
        if _is_unattended_request(message):
            continue
        if is_user_request(message):
            text = _user_prompt_in_message(message, allow_nudge=True)
            if text:
                return text
            continue
        if _is_tool_return_request(message):
            continue
        text = _user_prompt_in_message(message, allow_nudge=False)
        if text:
            return text
    return ""


def strip_live_context_text(content: object) -> str:
    """Plain user text from a `user-prompt` part's *content*, without `<live-context>`."""
    if isinstance(content, str):
        return split_live_context(content)[0].strip()
    if isinstance(content, (list, tuple)):
        return _join_strings(_without_live_context(list(content)))
    return ""


def last_part_text(messages: list, part_kind: str) -> str:
    """The text the last part of *part_kind* carried, newest message first."""
    for message in reversed(messages):
        for part in reversed(_parts_of(message)):
            if getattr(part, "part_kind", "") != part_kind:
                continue
            text = _flatten_content(getattr(part, "content", ""))
            if text.strip():
                return text
    return ""


def describe_tools(messages: list) -> str:
    """`Read, Shell — 3 ok, 1 failed`: the names that ran, and how they ended.

    Names and counts only. A call's arguments are the call, and a return's
    content is the machine's, so neither reaches the page.
    """
    names: list[str] = []
    ok = failed = 0
    for message in messages:
        for part in _parts_of(message):
            kind = getattr(part, "part_kind", "")
            if kind == "tool-call":
                name = str(getattr(part, "tool_name", "") or "")
                if name and name not in names:
                    names.append(name)
            elif kind == "tool-return":
                if getattr(part, "outcome", "success") == "success":
                    ok += 1
                else:
                    failed += 1
    if not names:
        return ""
    counts = f"{ok} ok" if not failed else f"{ok} ok, {failed} failed"
    return f"{', '.join(names)} \u2014 {counts}"


def _parts_of(message: object) -> list:
    return getattr(message, "parts", None) or []


def _without_live_context(items: list) -> list:
    if items and isinstance(items[-1], str):
        message, live_context = split_live_context(items[-1])
        if live_context is not None:
            if message.strip():
                items[-1] = message
            else:
                items.pop()
    return items


def _join_strings(items: list) -> str:
    return " ".join(
        item.strip() for item in items if isinstance(item, str) and item.strip()
    )


def _flatten_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        return " ".join(item for item in content if isinstance(item, str))
    return ""


def _is_unattended_request(message: object) -> bool:
    """Whether *message* carries a non-user channel (background process / session)."""
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, Mapping):
        return False
    return INPUT_CHANNEL_KEY in metadata and not is_user_request(message)


def _is_tool_return_request(message: object) -> bool:
    """Whether an unstamped request carries tool returns (e.g. with a round-meter note)."""
    return any(
        getattr(part, "part_kind", "") == "tool-return" for part in _parts_of(message)
    )


def _user_prompt_in_message(message: object, *, allow_nudge: bool) -> str:
    """Extract the user text from *message*'s `user-prompt` parts."""
    texts = [
        text
        for part in _parts_of(message)
        if getattr(part, "part_kind", "") == "user-prompt"
        and (text := strip_live_context_text(getattr(part, "content", "")))
    ]
    if not texts:
        return ""
    typed = [text for text in texts if not _SYSTEM_NOTE_RE.match(text)]
    if typed:
        return typed[-1]
    if allow_nudge:
        return texts[0]
    non_nudge = [text for text in texts if not _NUDGE_NOTE_RE.match(text)]
    return non_nudge[0] if non_nudge else ""
