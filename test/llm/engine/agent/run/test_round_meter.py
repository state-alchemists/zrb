"""The round-cost note rides the request it describes, and never the history.

A history processor runs before a turn's first round and never inside the rounds
after it, so the batch nudge can only speak at a turn's start: a turn that has
made twenty tool calls has never been told what the twenty-first costs. These
cover the wrapper that tells it — when the note appears, what it says, and the
shapes it must not take: a request made before the turn is long, a turn whose
model cannot batch, and a note left behind in the conversation.

Where the turn has got to is read from the conversation, so a turn that suspends
for an approval and resumes through a second run keeps its number. A note on the
very first request is not tested: `after_requests` at zero is the switch a user
turns off, so every case here crosses a threshold of two.
"""

from contextlib import asynccontextmanager

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.test import TestModel
from pydantic_ai.models.wrapper import WrapperModel

from zrb.config.config import CFG
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.common import create_agent
from zrb.llm.engine.agent.run.preparation import _paced_model, _PreparedRequest
from zrb.llm.engine.agent.run.round_meter import (
    METER_MARKER,
    NOTE_RESERVE_TOKENS,
    RoundMeterModel,
    _about_tokens,
    _requests_so_far,
    _with_note,
    reserve_note_tokens,
)
from zrb.llm.engine.agent.run.runner import run_agent


class RecordingModel(WrapperModel):
    """The wrapped model, keeping the messages each request would have sent."""

    def __init__(self, wrapped):
        super().__init__(wrapped)
        self.seen: list[list[ModelMessage]] = []

    async def request(self, messages, model_settings, model_request_parameters):
        self.seen.append(messages)
        return await super().request(messages, model_settings, model_request_parameters)

    @asynccontextmanager
    async def request_stream(
        self, messages, model_settings, model_request_parameters, run_context=None
    ):
        self.seen.append(messages)
        async with super().request_stream(
            messages, model_settings, model_request_parameters, run_context
        ) as response_stream:
            yield response_stream


class FailingModel(WrapperModel):
    """A provider that refuses its second request, and answers the others."""

    def __init__(self, wrapped):
        super().__init__(wrapped)
        self._requests = 0

    async def request(self, messages, model_settings, model_request_parameters):
        self._requests += 1
        if self._requests == 2:
            raise RuntimeError("provider unavailable")
        return await super().request(messages, model_settings, model_request_parameters)


class CountingLimiter(LLMLimiter):
    """A real limiter that keeps the content and the size each request was paced at.

    Subclassed rather than mocked so the pacing a request is given is the pacing
    a run gets: `acquire` still decides what fits, and nothing here waits.
    """

    def __init__(self):
        super().__init__()
        self.pacing_enabled = True
        self.paced: list[list[ModelMessage]] = []
        self.estimates: list[int | None] = []

    async def acquire(self, content, notifier=None, estimated_tokens=None):
        self.paced.append(content)
        self.estimates.append(estimated_tokens)
        await super().acquire(
            content, notifier=notifier, estimated_tokens=estimated_tokens
        )


def echo() -> str:
    """Answer with a word, so the model has a tool to call before it continues."""
    return "pong"


def _prompt(text: str = "ping") -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=text)])


def _reply(text: str = "pong") -> ModelResponse:
    return ModelResponse(parts=[TextPart(content=text)])


def _tool_result(call_id: str) -> ModelRequest:
    return ModelRequest(
        parts=[ToolReturnPart(tool_name="echo", content="pong", tool_call_id=call_id)]
    )


def _history(requests_made: int) -> list[ModelMessage]:
    """A turn that has already been answered *requests_made* times.

    Zero is a turn before its first request. Each request leaves a response, and
    its tool result is the request the next one sends.
    """
    messages: list[ModelMessage] = [_prompt()]
    for index in range(requests_made):
        messages.append(_reply())
        messages.append(_tool_result(f"c{index}"))
    return messages


async def _request(model, messages: list[ModelMessage]) -> None:
    """One plain request through *model*, as a run without a stream handler makes."""
    await model.request(messages, None, ModelRequestParameters())


async def _stream(model, messages: list[ModelMessage]) -> None:
    """One streamed request through *model*, as an interactive run makes."""
    async with model.request_stream(messages, None, ModelRequestParameters()):
        pass


def _metered(after_requests: int, *, model: object | None = None, limiter=None):
    """A meter around a recording model, and the recording.

    *model* is the model the meter wraps, so a test can name one the capability
    registry knows; the recorder sits outside it and sees what was sent.
    """
    recorder = RecordingModel(model if model is not None else TestModel())
    return RoundMeterModel(recorder, limiter or LLMLimiter(), after_requests), recorder


def _notes(messages: list[ModelMessage]) -> list[str]:
    """Every round-cost note the request carries, in the order it sent them."""
    return [
        part.content
        for message in messages
        for part in getattr(message, "parts", ())
        if isinstance(part, UserPromptPart)
        and isinstance(part.content, str)
        and METER_MARKER in part.content
    ]


@pytest.mark.asyncio
async def test_a_turn_under_the_threshold_is_left_alone():
    model, recorder = _metered(after_requests=3)

    await _request(model, _history(2))

    assert _notes(recorder.seen[0]) == []


@pytest.mark.asyncio
async def test_every_request_past_the_threshold_carries_the_note():
    """Metered after two: the third request of a turn is noted, and the fourth."""
    model, recorder = _metered(after_requests=2)

    await _request(model, _history(2))
    await _request(model, _history(3))

    assert [len(_notes(seen)) for seen in recorder.seen] == [1, 1]


@pytest.mark.asyncio
async def test_a_streamed_request_and_a_plain_one_are_metered_alike():
    """Both entries read the same conversation, so neither depends on the other."""
    model, recorder = _metered(after_requests=2)

    await _stream(model, _history(2))
    await _request(model, _history(2))

    assert _notes(recorder.seen[0]) == _notes(recorder.seen[1])


@pytest.mark.asyncio
async def test_a_resumed_turn_keeps_the_number_it_had():
    """A second `run_agent` after an approval reads a turn already under way.

    The count is in the conversation, not on the wrapper, so the half of a turn
    that resumes does not start over — the longest turns are the ones a person
    approved a call in.
    """
    _, recorder = _metered(after_requests=2)
    resumed = RoundMeterModel(recorder, LLMLimiter(), 2)

    await _request(resumed, _history(21))

    assert "request 22 of this turn" in _notes(recorder.seen[0])[0]


@pytest.mark.asyncio
async def test_the_note_names_the_request_and_what_it_re_sends():
    limiter = LLMLimiter()
    model, recorder = _metered(after_requests=2, limiter=limiter)
    messages = _history(2)

    await _request(model, messages)

    note = _notes(recorder.seen[0])[0]
    assert "request 3 of this turn" in note
    assert _about_tokens(limiter.count_tokens(messages)) in note
    assert "one response" in note


@pytest.mark.asyncio
async def test_the_note_rides_the_last_request_as_one_more_part():
    """No message is added: the request the model is about to answer carries it.

    Two requests in a row is a shape some providers refuse, and the tool
    result's request is where the model reads next anyway.
    """
    model, recorder = _metered(after_requests=2)
    messages = _history(2)

    await _request(model, messages)

    seen = recorder.seen[0]
    assert len(seen) == len(messages)
    assert isinstance(seen[-1], ModelRequest)
    assert len(seen[-1].parts) == len(messages[-1].parts) + 1
    assert isinstance(seen[-1].parts[-1], UserPromptPart)


@pytest.mark.asyncio
async def test_the_messages_given_to_the_meter_are_not_changed():
    """The run owns that list; a note written into it would reach the history."""
    model, _ = _metered(after_requests=2)
    messages = _history(2)

    await _request(model, messages)

    assert _notes(messages) == []
    assert len(messages[-1].parts) == 1


def test_a_history_that_does_not_end_in_a_request_gets_one():
    """Nothing to append to means a request of its own, so the note is never dropped.

    A run always sends a history ending in a request — a model that received a
    response as its last message would be answering itself — so this covers the
    helper directly rather than a shape a turn produces.
    """
    messages = [_prompt(), _reply()]

    annotated = _with_note(messages, "a note")

    assert len(annotated) == len(messages) + 1
    assert isinstance(annotated[-1], ModelRequest)
    assert annotated[-1].parts[0].content == "a note"


@pytest.mark.asyncio
async def test_a_switch_at_zero_meters_nothing():
    model, recorder = _metered(after_requests=0)

    await _request(model, _history(40))

    assert _notes(recorder.seen[0]) == []


@pytest.mark.asyncio
async def test_a_model_that_malforms_parallel_calls_is_not_metered():
    """The System Context has withdrawn the batch rule for it; a note would undo that."""
    model, recorder = _metered(after_requests=2, model=TestModel(model_name="glm-4.7"))

    await _request(model, _history(2))

    assert _notes(recorder.seen[0]) == []


def test_a_turn_is_counted_from_its_own_prompt():
    """A conversation several turns long counts only the turn the request belongs to."""
    earlier_turn = [_prompt("first"), _reply(), _tool_result("old"), _reply()]
    messages = [*earlier_turn, _prompt("second"), _reply(), _tool_result("new")]

    assert _requests_so_far(messages) == 1


def test_a_history_with_no_prompt_counts_from_zero():
    """A continuation zrb cannot place is told too little, not a number that is wrong."""
    assert _requests_so_far([_reply(), _tool_result("c1")]) == 0


def test_a_small_count_is_written_exactly_and_a_large_one_briefly():
    assert _about_tokens(950) == "950"
    assert _about_tokens(46_400) == "about 46k"
    assert _about_tokens(137_214) == "about 137k"
    assert _about_tokens(1_200_000) == "about 1.2M"


@pytest.mark.asyncio
async def test_a_long_turn_through_the_runner_carries_the_note_and_keeps_it_out_of_the_history(
    monkeypatch,
):
    """The whole point: the note reaches the provider, never the record.

    A turn whose tool call makes the model answer again makes two requests. With
    the switch at one, the second carries the note — and the history the turn
    returns does not, so the next turn cannot read a reminder about a round that
    is already over. The knob is set through the environment rather than through
    `CFG`, whose setter would leave the key set for the rest of the session.
    """
    field = type(CFG).LLM_ROUND_METER_AFTER_REQUESTS
    monkeypatch.setenv(field.env_key(CFG.ENV_PREFIX), "1")
    recorder = RecordingModel(TestModel(call_tools=["echo"]))

    _, history = await run_agent(
        agent=create_agent(
            model=recorder,
            tools=[echo],
            yolo=True,
            resolve_model=False,
        ),
        message="ping",
        message_history=[],
        limiter=LLMLimiter(),
    )

    assert len(recorder.seen) == 2
    assert _notes(recorder.seen[0]) == []
    assert len(_notes(recorder.seen[1])) == 1
    assert _notes(history) == []


@pytest.mark.asyncio
async def test_the_paced_size_is_the_request_that_is_sent(monkeypatch):
    """The note is added before pacing, not after it.

    `PacedModel` spends the budget on the request it is handed. A meter wrapped
    inside it would leave the note — a line the provider is charged for —
    uncounted; outside it, the paced content is the request as sent.
    """
    field = type(CFG).LLM_ROUND_METER_AFTER_REQUESTS
    monkeypatch.setenv(field.env_key(CFG.ENV_PREFIX), "1")
    limiter = CountingLimiter()

    await run_agent(
        agent=create_agent(
            model=TestModel(call_tools=["echo"]),
            tools=[echo],
            yolo=True,
            resolve_model=False,
        ),
        message="ping",
        message_history=[],
        limiter=limiter,
    )

    assert len(limiter.paced) == 2
    assert _notes(limiter.paced[0]) == []
    assert len(_notes(limiter.paced[1])) == 1


def test_the_fit_keeps_room_for_a_resumed_turn_s_note():
    """A resumed turn's first send is fitted and carries a note, so it needs room."""
    assert (
        reserve_note_tokens(_history(21), None, TestModel(), 20) == NOTE_RESERVE_TOKENS
    )


def test_a_fresh_turn_reserves_nothing_for_the_note():
    """The request that opens a turn is the turn's first, and never carries a note."""
    assert reserve_note_tokens(_history(40), "ping", TestModel(), 20) == 0


def test_a_switch_turned_off_or_a_model_that_cannot_batch_reserves_nothing():
    assert reserve_note_tokens(_history(21), None, TestModel(), 0) == 0
    assert (
        reserve_note_tokens(_history(21), None, TestModel(model_name="glm-4.7"), 20)
        == 0
    )


def test_the_note_s_room_is_not_reported_as_prompt():
    """The fit holds it back, but nothing may call it system-prompt cost.

    The composition and the round budget report `reserved_tokens` as what the
    prompt cost; the note's room is fit headroom for a line that is not the
    prompt, so it stays out of that number.
    """
    prepared = _PreparedRequest(
        history=[], reserved_tokens=100, note_reserve_tokens=NOTE_RESERVE_TOKENS
    )

    assert prepared.fit_reserve_tokens == 100 + NOTE_RESERVE_TOKENS
    assert prepared.composition.prompt_tokens == 100


@pytest.mark.asyncio
async def test_a_resumed_turn_s_first_request_is_paced_with_its_note():
    """The fit's estimate excludes the note; the pacing of that request must not.

    The first request of a run is credited with the size the fit measured, which
    is the history and the message. A resumed turn's first send also carries the
    note, and the budget has to be told, or the one request whose size is not
    counted at the boundary is also the one undercounted here.
    """
    prepared = _PreparedRequest(
        history=[],
        tokens=1_000,
        message_tokens=10,
        note_reserve_tokens=NOTE_RESERVE_TOKENS,
    )
    limiter = CountingLimiter()
    agent = create_agent(
        model=TestModel(), tools=[echo], yolo=True, resolve_model=False
    )

    model = _paced_model(prepared, agent, limiter, print)
    await model.request([_prompt()], None, ModelRequestParameters())

    assert limiter.estimates == [1_000 + 10 + NOTE_RESERVE_TOKENS]


@pytest.mark.asyncio
async def test_a_request_that_got_no_answer_is_counted_before_the_next_one():
    """A retry spends a request and leaves no response, so the count must add it.

    Without this, a retried round is told it is the request it already was, and
    a turn whose provider keeps failing reaches the threshold late.
    """
    model, recorder = _metered(after_requests=2, model=FailingModel(TestModel()))

    await _request(model, _history(2))
    with pytest.raises(RuntimeError):
        await _request(model, _history(2))
    await _request(model, _history(2))

    assert "request 3 of this turn" in _notes(recorder.seen[0])[0]
    assert "request 4 of this turn" in _notes(recorder.seen[2])[0]
