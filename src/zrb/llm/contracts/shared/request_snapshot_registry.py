"""The requests a process remembers, so a side agent can find the one its history continues."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Sequence
from dataclasses import replace

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)

from zrb.llm.contracts.shared.request_snapshot_model import ForkPoint, RequestSnapshot

# Enough for the conversations one process holds at once — a chat, its
# sub-agents, a hook's own run — and small enough that what it keeps alive is a
# handful of requests.
_REMEMBERED_REQUESTS = 8
_remembered: deque[RequestSnapshot] = deque(maxlen=_REMEMBERED_REQUESTS)
_remembered_lock = threading.Lock()


def remember_request(snapshot: RequestSnapshot) -> None:
    """Keep *snapshot* for a side agent that runs after its turn has ended.

    The summarizer compacts at the start of the next turn, when the turn that
    sent the request is gone; it finds the request again by the history it
    continues (`find_request_for`).
    """
    with _remembered_lock:
        _remembered.append(snapshot)


def find_request_for(messages: Sequence[ModelMessage]) -> RequestSnapshot | None:
    """The remembered request whose conversation *messages* continue, or None.

    Matched by value, not by session: a history whose leading messages equal a
    request's messages and its response is that conversation, whoever holds it.
    What may follow is only the results of calls the response made, each call
    answered at most once; the snapshot returned carries them as `answers`. A
    history with anything else after it has moved on, and the newest such
    snapshot does not describe it.
    """
    for snapshot in _newest_first():
        conversation = snapshot.conversation
        if len(messages) < len(conversation):
            continue
        answers = _answers_to(snapshot.response, messages[len(conversation) :])
        if answers is None:
            continue
        if list(messages[: len(conversation)]) == list(conversation):
            return replace(snapshot, answers=answers) if answers else snapshot
    return None


def find_extended_request(messages: Sequence[ModelMessage]) -> ForkPoint | None:
    """The remembered request whose whole conversation *messages* begins with.

    A compaction at a turn's start sees a history one message past the request it
    wants to continue — the prompt that opened the turn — and `find_request_for`
    refuses it, because a prompt is not a result. This asks what the cache needs
    and the snapshot can answer: does this history begin with everything a
    recorded request sent? A provider matches leading bytes, so that run is read
    at cache price and what the history has added since is paid for.

    The recorded conversation is required whole, not a shared beginning. The
    snapshot lends the fork its instructions, tool definitions and settings, so
    a partial match would lend them to a history that may belong to another
    agent: a history merely opening with the same message as a sub-agent's would
    be summarized under that sub-agent's instructions, and the provider would
    miss the cache anyway. Containment is the identity available here — the same
    run's next turn holds its whole previous conversation, and another run's
    does not.

    The newest request wins a tie. Two requests can hold the same conversation
    with different parameters — a sub-agent and the turn that prompted it — and
    the later one is the bytes the provider saw last, so it is both the snapshot
    whose prefix is most likely still cached and the settings the run last used.

    The fork replays the history itself rather than the recorded conversation, so
    the summary still describes what happened. A history containing no recorded
    conversation whole is not a continuation at all, and `None` comes back: the
    history is quoted as text instead.
    """
    best: RequestSnapshot | None = None
    for snapshot in _newest_first():
        conversation = snapshot.conversation
        if _shared_prefix_length(conversation, messages) != len(conversation):
            continue
        if best is None or len(conversation) > len(best.conversation):
            best = snapshot
    return ForkPoint.after(best, messages) if best is not None else None


def describe_history_divergence(messages: Sequence[ModelMessage]) -> str:
    """Why no remembered request matched *messages*, for the log.

    Names the closest remembered request and how much of it this history still
    begins with, so a request that was recorded but rewritten since reads as a
    partial match instead of one that never existed. Every remembered request is
    measured, not only the newest: sub-agents and hooks record into the same
    registry, and the newest of them may share nothing with this history.
    """
    candidates = _oldest_first()
    if not candidates:
        return "no request is recorded in this process"
    measured = [
        (_shared_prefix_length(snapshot.conversation, messages), snapshot)
        for snapshot in candidates
    ]
    shared, closest = max(measured, key=lambda pair: pair[0])
    return (
        f"the closest of {len(candidates)} recorded requests "
        f"({len(closest.conversation)} messages) shares its first {shared} with "
        f"this history ({len(messages)} messages)"
    )


def _oldest_first() -> list[RequestSnapshot]:
    with _remembered_lock:
        return list(_remembered)


def _newest_first() -> list[RequestSnapshot]:
    return _oldest_first()[::-1]


def _shared_prefix_length(
    conversation: Sequence[ModelMessage], messages: Sequence[ModelMessage]
) -> int:
    """How many leading messages the two hold in common."""
    limit = min(len(conversation), len(messages))
    index = 0
    while index < limit and conversation[index] == messages[index]:
        index += 1
    return index


def _answers_to(
    response: ModelResponse, rest: Sequence[ModelMessage]
) -> tuple[ToolReturnPart, ...] | None:
    """The tool results in *rest*, or None when *rest* is more than results to
    *response*'s calls, one each."""
    calls = {
        part.tool_call_id for part in response.parts if isinstance(part, ToolCallPart)
    }
    answers: list[ToolReturnPart] = []
    for message in rest:
        if not isinstance(message, ModelRequest):
            return None
        for part in message.parts:
            if not isinstance(part, ToolReturnPart) or part.tool_call_id not in calls:
                return None
            calls.discard(part.tool_call_id)
            answers.append(part)
    return tuple(answers)
