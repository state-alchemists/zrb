"""Matching a stored history to the request that sent it, and saying why not.

The rule a compaction's fork rests on: a history continues a request when its
leading messages equal the request's, its response, and nothing but that
response's tool results. `find_prefix_for` asks the weaker question the cache
needs, for a history that has moved on since.
"""

from __future__ import annotations

import copy

from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.test import TestModel

from zrb.llm.contracts.shared.request_snapshot import (
    RequestSnapshot,
    find_prefix_for,
    find_request_for,
    remember_request,
)


def _remembered_snapshot(text: str) -> RequestSnapshot:
    snapshot = RequestSnapshot(
        model=TestModel(),
        messages=(ModelRequest(parts=[UserPromptPart(content=text)]),),
        response=ModelResponse(
            parts=[ToolCallPart(tool_name="final_result", tool_call_id="c1")]
        ),
        model_settings=None,
        parameters=ModelRequestParameters(),
    )
    remember_request(snapshot)
    return snapshot


def test_a_history_is_matched_to_the_request_that_sent_it():
    snapshot = _remembered_snapshot("registry ask one")
    answered = ModelRequest(
        parts=[
            ToolReturnPart(tool_name="final_result", content="ok", tool_call_id="c1")
        ]
    )

    assert find_request_for(snapshot.conversation) is snapshot
    # Copies match too: a stored history is not the run's own objects. The
    # history's own answer to the call travels with the match.
    found = find_request_for(copy.deepcopy([*snapshot.conversation, answered]))
    assert found is not None
    assert found.conversation == snapshot.conversation
    assert found.answers == tuple(answered.parts)


def test_only_answers_to_the_responses_calls_one_each_continue_it():
    snapshot = _remembered_snapshot("registry ask three")

    def answer(call_id: str) -> ModelRequest:
        return ModelRequest(
            parts=[ToolReturnPart(tool_name="x", content="ok", tool_call_id=call_id)]
        )

    assert find_request_for([*snapshot.conversation, answer("other")]) is None
    assert (
        find_request_for([*snapshot.conversation, answer("c1"), answer("c1")]) is None
    )


def test_a_history_that_moved_on_matches_no_request():
    snapshot = _remembered_snapshot("registry ask two")
    asked_again = ModelRequest(parts=[UserPromptPart(content="and another thing")])

    assert find_request_for([*snapshot.conversation, asked_again]) is None
    assert find_request_for(snapshot.conversation[:1]) is None
    assert find_request_for([]) is None


def test_a_history_that_moved_on_still_forks_its_shared_beginning():
    """A turn's opening prompt sits one message past the request, unsendable as
    a continuation. The beginning it still shares is what the cache serves."""
    snapshot = _remembered_snapshot("registry ask five")
    opened = ModelRequest(parts=[UserPromptPart(content="and now this")])
    history = [*snapshot.conversation, opened]

    point = find_prefix_for(history)

    assert point is not None
    assert point.shared == len(snapshot.conversation)
    assert point.is_exact_continuation is False
    # The fork replays the history itself, so the summary describes it as it is.
    assert list(point.messages) == history


def test_a_history_sharing_no_first_message_is_not_a_continuation():
    _remembered_snapshot("registry ask six")
    elsewhere = [ModelRequest(parts=[UserPromptPart(content="somewhere else")])]

    assert find_prefix_for(elsewhere) is None


def test_a_history_that_diverged_says_where_and_counts_what_it_read():
    from zrb.llm.contracts.shared import request_snapshot

    snapshot = _remembered_snapshot("registry ask four")
    edited = [
        ModelRequest(parts=[UserPromptPart(content="rewritten since")]),
        *snapshot.conversation[1:],
    ]

    said = request_snapshot.describe_history_divergence(edited)

    assert "shares its first 0 with this history (2 messages)" in said
    assert "the closest of" in said and "recorded requests" in said
