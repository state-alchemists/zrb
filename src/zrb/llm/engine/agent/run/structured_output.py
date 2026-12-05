"""The output tool's call in a run's history: dropping the ones a retry rejected.

pydantic-ai stores an `output_type` answer as a `final_result` tool call and its
return. The record keeps that exchange as the model produced it: the call is
what the model wrote, and the screen, replay and the transcript render it.

A validation retry leaves an earlier output call behind, answered by a retry
prompt that asks the model again rather than by a tool return. That exchange is
not a tool pair a request can replay, so it is removed before the history is
stored.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME

if TYPE_CHECKING:
    from zrb.llm.engine.agent.types import ModelMessage


def drop_rejected_output_calls(
    messages: list["ModelMessage"],
    tool_name: str = OUTPUT_TOOL_NAME,
) -> list["ModelMessage"]:
    """*messages* without an output call that was asked for again.

    pydantic-ai answers an invalid output call with a tool return whose outcome
    is `retried` rather than an answer, and stores the accepted call beside a
    plain return. A call answered that way is not the reply, so it is removed
    together with the return that rejected it. A call with no return at all —
    the answer given as a retry prompt by an older provider — goes the same way.

    A history whose output calls all hold an answer is returned unchanged, and
    a history with no output call passes through, so a text turn and a deferred
    answer are left alone.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelRequest, ModelResponse

    rejected = _call_ids_without_answer(messages, tool_name)
    if not rejected:
        return list(messages)

    kept: list["ModelMessage"] = []
    for message in messages:
        if not isinstance(message, (ModelRequest, ModelResponse)):
            kept.append(message)
            continue
        parts = [
            part
            for part in message.parts
            if not (
                getattr(part, "tool_name", None) == tool_name
                and getattr(part, "tool_call_id", None) in rejected
            )
        ]
        if parts:
            kept.append(dataclasses.replace(message, parts=parts))
        # A message left with no parts held only a rejected exchange.
    return kept


def _call_ids_without_answer(
    messages: list["ModelMessage"], tool_name: str
) -> "set[str]":
    """The output calls in *messages* that no return answered."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ToolCallPart, ToolReturnPart

    calls: set[str] = set()
    answered: set[str] = set()
    for message in messages:
        for part in getattr(message, "parts", []):
            if getattr(part, "tool_name", None) != tool_name:
                continue
            call_id = getattr(part, "tool_call_id", None)
            if call_id is None:
                continue
            if isinstance(part, ToolCallPart):
                calls.add(call_id)
            elif isinstance(part, ToolReturnPart):
                if getattr(part, "outcome", "success") != "retried":
                    answered.add(call_id)
    return calls - answered
