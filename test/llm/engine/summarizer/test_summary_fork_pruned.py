"""A compaction forks the last request from the raw history, not the pruned one.

A turn's start prunes the last turn's fat tool results before it compacts, but
the request that turn sent held them raw. The history the compaction was handed
is therefore not that request's continuation, while the raw copy it was cut from
is, and the provider's cache is of the raw bytes.
"""

from dataclasses import replace

import pytest
from pydantic_ai.messages import ModelRequest, ToolReturnPart, UserPromptPart

from zrb.config.config import CFG
from zrb.llm.contracts.shared.request_snapshot import RecordRequest, remember_request
from zrb.llm.engine.agent.common import create_agent
from zrb.llm.engine.summarizer.history_summarizer import summarize_history, summary_flow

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


def _pruned(messages: list) -> list:
    """*messages* with every tool result cut down, as a turn's start prunes them."""

    def cut(part):
        if isinstance(part, ToolReturnPart):
            return replace(part, content="head ... pruned ... tail")
        return part

    return [
        (
            replace(message, parts=[cut(part) for part in message.parts])
            if isinstance(message, ModelRequest)
            else message
        )
        for message in messages
    ]


@pytest.mark.asyncio
async def test_a_pruned_history_past_the_request_forks_from_its_raw_copy(
    openai_endpoint, tool_call_answer, stores
):
    """The compaction sees the prompt that opened the turn, one message past the
    request, and a last turn's result already pruned. The pruned copy holds no
    recorded request whole, but the raw copy does, so the summary is the turn's
    request read from the cache and not the history quoted as text."""
    endpoint = openai_endpoint(
        [
            tool_call_answer("Read", {"path": "parser.py"}),
            {"content": "The parser is fixed."},
            {"content": SNAPSHOT},
        ]
    )
    recorder = RecordRequest()
    turn_agent = create_agent(
        model=endpoint.model(),
        system_prompt="You are the turn's agent.",
        tools=[Read],
        yolo=True,
        resolve_model=False,
    )
    result = await turn_agent.run("Fix the parser.", capabilities=[recorder])
    remember_request(recorder.snapshot)
    opened = ModelRequest(parts=[UserPromptPart(content="Now fix the lexer.")])
    raw = [*result.all_messages(), opened]

    summarized = await summarize_history(
        _pruned(raw),
        agent=create_agent(
            model=endpoint.model("fake"),
            system_prompt="You summarize conversations.",
            resolve_model=False,
        ),
        limiter=_Limiter(),
        conversational_token_threshold=100_000,
        force=True,
        session_name="forks-a-pruned-history",
        history_dir=str(stores),
        verbatim_source=raw,
    )

    turn, forked = endpoint.bodies[1], endpoint.bodies[2]
    assert len(endpoint.bodies) == 3
    assert forked["tools"] == turn["tools"]
    # What the turn sent, the raw result included, is the leading bytes.
    assert forked["messages"][: len(turn["messages"])] == turn["messages"]
    assert "contents of parser.py" in str(turn["messages"])
    assert "pruned ... tail" not in str(forked["messages"])
    assert "Now fix the lexer." in str(forked["messages"])
    assert "parser fixed" in str(summarized[0])


def test_a_raw_copy_holding_no_recorded_request_forks_nothing():
    """Trying the raw copy first must not lend a request to a history that is not
    its conversation: raw or pruned, one without the whole recorded request is
    quoted."""
    elsewhere = [ModelRequest(parts=[UserPromptPart(content="Some other chat.")])]
    find = summary_flow.find_compaction_fork

    assert find(_pruned(elsewhere), elsewhere, None) is None
    assert find(elsewhere, None, None) is None
