"""Counting the tools a run called and the calls that failed, from its messages."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator

from zrb.llm.contracts.shared.usage_log.constants import (
    _ANSWERING_KINDS,
    _FAILED_OUTCOMES,
)


def count_tool_calls(
    messages: Iterable[object],
    output_tool_name: str = "",
    pending_call_ids: Collection[str] = (),
) -> tuple[dict[str, int], dict[str, int]]:
    """Calls and failures per tool name across a run's *messages*.

    Read off the messages the run already holds, once per round, so nothing
    runs per token or per tool call. A call is a tool-call part; a failure is a
    tool return whose outcome is `failed` or `retried` (the tool raised, the model
    sent bad arguments, or the tool asked to be retried), the older retry
    prompt addressed to a tool, or a call that never got a return at all — a
    name that does not exist, or a round that stopped before the answer came
    back. Parts are read by their `part_kind` rather than their class, which
    keeps this module free of a `pydantic_ai` import. Only names are kept —
    never arguments.

    *output_tool_name* is the agent's output tool: its call carries the answer
    rather than doing work, so it is left out of both maps. That makes the count
    a count of the tools the model reached for, which is what a reader asks.

    *pending_call_ids* are the calls the run left waiting on purpose — deferred
    for a tool this build does not host, or held for approval — so a call with
    no result yet is not a failure. A caller that cannot say passes none, and
    then every unanswered call counts as one.
    """
    calls: dict[str, int] = {}
    errors: dict[str, int] = {}
    answered: set[str] = set()
    unanswered: list[tuple[str, str]] = []
    for part in _tool_parts(messages):
        kind, name, call_id = _named_part(part)
        if not name or name == output_tool_name:
            continue
        if kind == "tool-call":
            calls[name] = calls.get(name, 0) + 1
            unanswered.append((call_id, name))
        elif _is_failure(part, kind):
            errors[name] = errors.get(name, 0) + 1
        if kind in _ANSWERING_KINDS and call_id:
            # An older retry prompt answers the call it rejects just as a
            # retried return does; without this its call is counted twice.
            answered.add(call_id)
    _count_unanswered_requests(unanswered, answered, pending_call_ids, errors)
    return calls, errors


def pending_tool_call_ids(output: object) -> set[str]:
    """The ids of the calls a run left waiting, not failed.

    A deferred `output` is a run that stopped on purpose: the model asked for
    tools this process hands to someone else, or for calls a person has yet to
    approve. Those calls carry no tool return, and `count_tool_calls` would
    read that silence as a failure, so a writer that can see the output hands
    the ids over. Anything else — a plain answer, a sentence, a test double —
    leaves nothing waiting.
    """
    # lazy: heavy third-party — a deferred output is rare, and this module's
    # counter is otherwise free of pydantic_ai.
    from pydantic_ai import DeferredToolRequests

    if not isinstance(output, DeferredToolRequests):
        return set()
    waiting: list[object] = []
    for field_name in ("calls", "approvals"):
        parts = getattr(output, field_name, ())
        # A test double standing in for the output carries neither as a list;
        # nothing is waiting there, and nothing may be read out of a mock.
        if isinstance(parts, (list, tuple)):
            waiting.extend(parts)
    waiting_ids: set[str] = set()
    for part in waiting:
        call_id = getattr(part, "tool_call_id", "")
        if isinstance(call_id, str) and call_id:
            waiting_ids.add(call_id)
    return waiting_ids


def _tool_parts(messages: Iterable[object]) -> Iterator[object]:
    """Every part of every message, or nothing when a message holds none."""
    for message in messages:
        yield from getattr(message, "parts", None) or ()


def _named_part(part: object) -> tuple[str, str, str]:
    """(kind, tool name, call id) of a part that names a tool, else empty strings.

    A part with no name is not a tool part: a prose part, a reasoning part, or a
    return the framework wrote for the whole response.
    """
    kind = getattr(part, "part_kind", "")
    name = getattr(part, "tool_name", None)
    if not isinstance(name, str) or not name:
        return "", "", ""
    call_id = getattr(part, "tool_call_id", "")
    return kind, name, call_id if isinstance(call_id, str) else ""


def _is_failure(part: object, kind: str) -> bool:
    """Whether a part is a failure notice rather than a result."""
    if kind == "retry-prompt":
        return True
    return kind == "tool-return" and getattr(part, "outcome", "") in _FAILED_OUTCOMES


def _count_unanswered_requests(
    unanswered: list[tuple[str, str]],
    answered: set[str],
    pending_call_ids: Collection[str],
    errors: dict[str, int],
) -> None:
    """Add one failure for every call that never got a result.

    A call with no id cannot be matched to a result in a history written before
    ids were kept; it is left out rather than guessed at.
    """
    for call_id, name in unanswered:
        if not call_id or call_id in answered or call_id in pending_call_ids:
            continue
        errors[name] = errors.get(name, 0) + 1
