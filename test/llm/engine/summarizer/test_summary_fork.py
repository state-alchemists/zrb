"""A compaction may continue the conversation's last request instead of chunking it.

The turn is built by zrb's own `create_agent` against a fake OpenAI-compatible
endpoint, and the tests read the JSON bodies it receives: a fork must reach the
wire as the turn's request, extended, and anything else must not change.
"""

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.shared.request_fork import RecordRequest, remember_request
from zrb.llm.engine.agent.common import create_agent
from zrb.llm.engine.summarizer.history_summarizer import summarize_history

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


async def _compact(endpoint, history, stores) -> list:
    summarizer = create_agent(
        model=endpoint.model(),
        system_prompt="You summarize conversations.",
        resolve_model=False,
    )
    return await summarize_history(
        history,
        agent=summarizer,
        limiter=_Limiter(),
        conversational_token_threshold=100_000,
        force=True,
        session_name="bold-arch-1234",
        history_dir=str(stores),
    )


@pytest.mark.asyncio
async def test_a_forked_summary_resends_the_turn_and_asks_last(
    openai_endpoint, tool_call_answer, stores, monkeypatch
):
    monkeypatch.setattr(CFG, "LLM_CONVERSATIONAL_SUMMARIZATION_FORK", True)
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
async def test_with_the_setting_off_the_summary_reads_chunks(
    openai_endpoint, stores, monkeypatch
):
    monkeypatch.setattr(CFG, "LLM_CONVERSATIONAL_SUMMARIZATION_FORK", False)
    endpoint = openai_endpoint(
        [{"content": "The parser is fixed."}, {"content": SNAPSHOT}]
    )
    history = await _turn(endpoint, "Fix the parser in fork test two.")

    await _compact(endpoint, history, stores)

    chunked = endpoint.bodies[1]
    assert "tools" not in chunked
    assert chunked["messages"][0] == {
        "role": "system",
        "content": "You summarize conversations.",
    }


@pytest.mark.asyncio
async def test_a_history_no_request_sent_reads_chunks(
    openai_endpoint, stores, monkeypatch
):
    """A history that moved past the request is not the conversation it sent."""
    monkeypatch.setattr(CFG, "LLM_CONVERSATIONAL_SUMMARIZATION_FORK", True)
    endpoint = openai_endpoint(
        [{"content": "The parser is fixed."}, {"content": SNAPSHOT}]
    )
    history = await _turn(endpoint, "Fix the parser in fork test three.")
    edited = [*history[:-1], history[0]]

    await _compact(endpoint, edited, stores)

    assert "tools" not in endpoint.bodies[1]


@pytest.mark.asyncio
async def test_a_failed_fork_falls_back_to_chunks(openai_endpoint, stores, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_CONVERSATIONAL_SUMMARIZATION_FORK", True)
    endpoint = openai_endpoint(
        [{"content": "The parser is fixed."}, 400, {"content": SNAPSHOT}]
    )
    history = await _turn(endpoint, "Fix the parser in fork test four.")

    result = await _compact(endpoint, history, stores)

    assert "tools" in endpoint.bodies[1]
    assert "tools" not in endpoint.bodies[2]
    assert "parser fixed" in str(result[0])
