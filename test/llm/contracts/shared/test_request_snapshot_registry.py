"""Matching a stored history to the request that sent it, and saying why not.

The rule a compaction's fork rests on: a history continues a request when its
leading messages equal the request's, its response, and nothing but that
response's tool results. `find_extended_request` asks the question the cache
needs, for a history that has moved on since, and requires the whole recorded
conversation to be there: the snapshot lends the fork its instructions and tools.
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
    find_extended_request,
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


def test_a_history_that_moved_on_still_forks_the_request_it_holds():
    """A turn's opening prompt sits one message past the request, unsendable as
    a continuation. The run the request sent is still what the cache serves."""
    snapshot = _remembered_snapshot("registry ask five")
    opened = ModelRequest(parts=[UserPromptPart(content="and now this")])
    history = [*snapshot.conversation, opened]

    point = find_extended_request(history)

    assert point is not None
    assert point.shared == len(snapshot.messages)
    assert point.is_exact_continuation is False
    # The fork replays the history itself, so the summary describes it as it is.
    assert list(point.messages) == history


def test_a_history_holding_no_recorded_conversation_is_not_a_continuation():
    _remembered_snapshot("registry ask six")
    elsewhere = [ModelRequest(parts=[UserPromptPart(content="somewhere else")])]

    assert find_extended_request(elsewhere) is None


def test_a_history_that_only_opens_like_a_request_is_not_forked():
    """The snapshot lends the fork its instructions and tools, so one message in
    common is not identity: another agent's conversation, the same opening."""
    opening = ModelRequest(parts=[UserPromptPart(content="registry ask seven")])
    remember_request(
        RequestSnapshot(
            model=TestModel(),
            messages=(
                opening,
                ModelRequest(parts=[UserPromptPart(content="a sub-agent's turn")]),
            ),
            response=ModelResponse(
                parts=[ToolCallPart(tool_name="final_result", tool_call_id="c9")]
            ),
            model_settings=None,
            parameters=ModelRequestParameters(),
        )
    )
    elsewhere = [
        opening,
        ModelRequest(parts=[UserPromptPart(content="the conversation's own turn")]),
    ]

    assert find_extended_request(elsewhere) is None


def test_a_history_takes_the_request_it_holds_not_the_one_it_opens_like():
    opening = ModelRequest(parts=[UserPromptPart(content="registry ask eight")])
    remember_request(
        RequestSnapshot(
            model=TestModel(),
            messages=(opening,),
            response=ModelResponse(
                parts=[ToolCallPart(tool_name="a_sub_agents_tool", tool_call_id="c8")]
            ),
            model_settings=None,
            parameters=ModelRequestParameters(),
        )
    )
    held = _remembered_snapshot("registry ask eight")
    opened = ModelRequest(parts=[UserPromptPart(content="and now this")])

    point = find_extended_request([*held.conversation, opened])

    assert point is not None
    assert point.snapshot is held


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


def test_a_history_prefers_the_newest_request_it_holds_equally_well():
    """Two requests with the same conversation: the later one is the bytes the
    provider saw last, so it is the one a fork continues."""
    opening = ModelRequest(parts=[UserPromptPart(content="registry ask nine")])
    response = ModelResponse(
        parts=[ToolCallPart(tool_name="final_result", tool_call_id="c7")]
    )

    def remembered(allow_text: bool) -> RequestSnapshot:
        snapshot = RequestSnapshot(
            model=TestModel(),
            messages=(opening,),
            response=response,
            model_settings=None,
            parameters=ModelRequestParameters(allow_text_output=allow_text),
        )
        remember_request(snapshot)
        return snapshot

    remembered(allow_text=False)
    newest = remembered(allow_text=True)
    opened = ModelRequest(parts=[UserPromptPart(content="and now this")])

    point = find_extended_request([opening, response, opened])

    assert point is not None
    assert point.snapshot is newest
