"""A compaction continues the conversation's last request, or waits until it can.

The turn is built by zrb's own `create_agent` against a fake OpenAI-compatible
endpoint, and the tests read the JSON bodies it receives: a fork must reach the
wire as the turn's request, extended, and anything else must not change.
"""

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart

from zrb.config.config import CFG
from zrb.llm.contracts.shared.request_snapshot import RecordRequest, remember_request
from zrb.llm.engine.agent.common import create_agent
from zrb.llm.engine.summarizer.history_summarizer import (
    create_summarizer_history_processor,
    summarize_history,
    summary_flow,
)

_SECTIONS = (
    "where_we_are",
    "now",
    "next",
    "open_questions",
    "done",
    "decisions",
    "landmines",
    "constraints",
    "files",
    "active_skills",
)
SNAPSHOT = "<state_snapshot>{}</state_snapshot>".format(
    "".join(f"<{section}>parser fixed</{section}>" for section in _SECTIONS)
)


def Read(path: str) -> str:
    """Read a file."""
    return f"contents of {path}"


class _Limiter:
    """Token counting by characters, so a test needs no tokenizer."""

    def count_tokens(self, content):
        if isinstance(content, str):
            return len(content) // 4
        if isinstance(content, list):
            return sum(self.count_tokens(item) for item in content)
        return 10

    def truncate_text(self, text: str, limit: int) -> str:
        return text[:limit]


@pytest.fixture
def stores(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_USAGE_DIR", str(tmp_path / "usage"), raising=False)
    monkeypatch.setattr(
        CFG, "LLM_MEMORY_DIR", str(tmp_path / "no-memory"), raising=False
    )
    return tmp_path


async def _turn(endpoint, ask: str) -> list:
    """Run one turn, remember its last request as the runner does, return its history."""
    recorder = RecordRequest()
    agent = create_agent(
        model=endpoint.model(),
        system_prompt="You are the turn's agent.",
        tools=[Read],
        yolo=True,
        resolve_model=False,
    )
    result = await agent.run(ask, capabilities=[recorder])
    remember_request(recorder.snapshot)
    return result.all_messages()


def _summarizer(endpoint, model: str = "fake"):
    return create_agent(
        model=endpoint.model(model),
        system_prompt="You summarize conversations.",
        resolve_model=False,
    )


async def _compact(
    endpoint, history, stores, model: str = "fake", session: str = "bold-arch-1234"
) -> list:
    return await summarize_history(
        history,
        agent=_summarizer(endpoint, model),
        limiter=_Limiter(),
        conversational_token_threshold=100_000,
        force=True,
        session_name=session,
        history_dir=str(stores),
    )


@pytest.mark.asyncio
async def test_a_forked_summary_resends_the_turn_and_asks_last(
    openai_endpoint, tool_call_answer, stores
):
    endpoint = openai_endpoint(
        [
            tool_call_answer("Read", {"path": "parser.py"}),
            {"content": "The parser is fixed."},
            {"content": SNAPSHOT},
        ]
    )
    history = await _turn(endpoint, "Fix the parser in fork test one.")

    result = await _compact(endpoint, history, stores)

    turn, forked = endpoint.bodies[1], endpoint.bodies[2]
    assert forked["tools"] == turn["tools"]
    sent = turn["messages"]
    assert forked["messages"][: len(sent)] == sent
    task = forked["messages"][-1]
    assert task["role"] == "user"
    assert task["content"].startswith("# Compaction")
    assert "<state_snapshot>" in task["content"]
    assert len(endpoint.bodies) == 3
    assert "parser fixed" in str(result[0])


@pytest.mark.asyncio
async def test_a_summarizer_that_calls_a_tool_is_told_its_one_task(
    openai_endpoint, tool_call_answer, stores
):
    """The turn's tools are on the wire for the cache; the summarizer holds none,
    so a call is refused before it runs and the refusal re-aligns it."""
    endpoint = openai_endpoint(
        [
            {"content": "The parser is fixed."},
            tool_call_answer("Read", {"path": "parser.py"}),
            {"content": SNAPSHOT},
        ]
    )
    history = await _turn(endpoint, "Fix the parser in fork test six.")

    result = await _compact(endpoint, history, stores, session="calls-a-tool")

    refusal = str(endpoint.bodies[2]["messages"][-1])
    assert "Unknown tool name" in refusal
    assert "You may call no tool." in refusal
    assert "<state_snapshot> block" in refusal
    assert "parser fixed" in str(result[0])


@pytest.mark.asyncio
async def test_a_summarizer_on_another_model_waits_a_turn(openai_endpoint, stores):
    """A cache belongs to one model: another model's summary cannot fork it."""
    endpoint = openai_endpoint([{"content": "The parser is fixed."}])
    history = await _turn(endpoint, "Fix the parser in fork test two.")

    result = await _compact(
        endpoint, history, stores, model="other", session="waits-for-a-model"
    )

    assert result == history
    assert len(endpoint.bodies) == 1


@pytest.mark.asyncio
async def test_a_history_no_request_sent_waits_a_turn(openai_endpoint, stores):
    """A history that moved past the request is not the conversation it sent."""
    endpoint = openai_endpoint([{"content": "The parser is fixed."}])
    history = await _turn(endpoint, "Fix the parser in fork test three.")
    edited = [*history[:-1], history[0]]

    result = await _compact(endpoint, edited, stores, session="waits-for-a-request")

    assert result == edited
    assert len(endpoint.bodies) == 1


@pytest.mark.asyncio
async def test_a_failed_fork_leaves_the_history(openai_endpoint, stores):
    endpoint = openai_endpoint([{"content": "The parser is fixed."}, 400])
    history = await _turn(endpoint, "Fix the parser in fork test four.")

    result = await _compact(endpoint, history, stores)

    assert result == history
    assert "tools" in endpoint.bodies[1]
    assert len(endpoint.bodies) == 2


@pytest.mark.asyncio
async def test_a_compress_with_nothing_to_fork_runs_after_the_next_turn(
    openai_endpoint, stores
):
    """`/compress` on a history no request sent yet is remembered: the next
    compaction that can fork runs it, under the threshold or not."""
    endpoint = openai_endpoint(
        [{"content": "The parser is fixed."}, {"content": SNAPSHOT}]
    )
    loaded = [ModelRequest(parts=[UserPromptPart(content="Loaded from disk.")])]

    assert await _compact(endpoint, loaded, stores) == loaded
    assert endpoint.bodies == []

    history = await _turn(endpoint, "Fix the parser in fork test five.")
    processor = create_summarizer_history_processor(
        conversational_agent=_summarizer(endpoint),
        limiter=_Limiter(),
        conversational_token_threshold=100_000,
        session_name="bold-arch-1234",
        history_dir=str(stores),
    )
    result = await processor(history, 0)

    assert len(endpoint.bodies) == 2
    assert "parser fixed" in str(result[0])
    assert not summary_flow.is_compaction_deferred("bold-arch-1234")
