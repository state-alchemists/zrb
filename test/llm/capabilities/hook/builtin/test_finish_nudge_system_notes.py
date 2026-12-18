"""What the judge holds an answer to when a nudge arrives beside the user's words."""

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)

from zrb.llm.capabilities.hook.manager import HookManager

_NUDGE = "[nudge 12:00, not typed by the user] Check AvatarStatus and say hello."


def _request(*texts: str) -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=t) for t in texts])


async def _judged_request(gate, stop, turn) -> str:
    with gate(report="done") as (seen, _):
        await stop(HookManager(search_dirs=[]), turn=turn, turn_id="t1")
    return seen[0].event_data


@pytest.mark.asyncio
async def test_a_nudge_beside_typed_words_is_not_the_ask(gate, stop):
    request = await _judged_request(
        gate,
        stop,
        [
            _request(_NUDGE, "I have my lunch btw"),
            ModelResponse(parts=[TextPart(content="Enjoy your lunch.")]),
        ],
    )
    asked = request.split("Files written through the file tools")[0]
    assert "began with this message:\n\nI have my lunch btw" in asked
    assert "did not write it" in asked
    assert "Check AvatarStatus" in asked  # shown, but labelled as the system's
    assert asked.index("did not write it") < asked.index("Check AvatarStatus")


@pytest.mark.asyncio
async def test_a_system_marker_beside_typed_words_is_not_the_ask(gate, stop):
    request = await _judged_request(
        gate,
        stop,
        [
            _request("[SYSTEM GOAL] keep going", "Rename the module."),
            ModelResponse(parts=[TextPart(content="Renamed.")]),
        ],
    )
    assert "began with this message:\n\nRename the module." in request


@pytest.mark.asyncio
async def test_a_nudge_alone_is_the_whole_job(gate, stop):
    """With no user words, the system's errand is what the turn was for."""
    request = await _judged_request(
        gate,
        stop,
        [
            _request(_NUDGE),
            ModelResponse(parts=[TextPart(content="Said hello.")]),
        ],
    )
    assert "began with this message:\n\n" + _NUDGE in request
    assert "did not write it" not in request


@pytest.mark.asyncio
async def test_a_plain_request_reads_as_before(gate, stop):
    request = await _judged_request(
        gate,
        stop,
        [
            _request("Fix the parser."),
            ModelResponse(parts=[TextPart(content="Fixed.")]),
        ],
    )
    assert "began with this message:\n\nFix the parser." in request
    assert "did not write it" not in request
