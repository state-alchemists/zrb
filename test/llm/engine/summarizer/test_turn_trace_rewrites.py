"""With the turn trace on, a compaction and a pruned tool result each leave a
line naming the rule and the size before and after."""

import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.usage import RunUsage

from zrb.config.config import CFG
from zrb.llm.contracts.shared.usage_log import CompactionDetail
from zrb.llm.engine.summarizer import summarize_history, summarize_messages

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
_SNAPSHOT = (
    "<state_snapshot>"
    + "".join(f"<{name}>x</{name}>" for name in _SECTIONS)
    + "</state_snapshot>"
)


class _Limiter:
    def get_effective_context_window(self, model) -> int:
        return 1_000_000

    def count_tokens(self, content):
        if isinstance(content, str):
            return len(content)
        if isinstance(content, list):
            return sum(self.count_tokens(item) for item in content)
        if hasattr(content, "parts"):
            return sum(
                self.count_tokens(getattr(p, "content", "")) for p in content.parts
            )
        return 10

    def truncate_text(self, text: str, limit: int) -> str:
        return text[:limit]


class _Agent:
    model = None

    async def run(self, text: str):
        return SimpleNamespace(
            output=_SNAPSHOT,
            usage=RunUsage(input_tokens=100, output_tokens=10, requests=1),
            response=SimpleNamespace(model_name="fake:small"),
        )


@pytest.fixture
def traced(tmp_path, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_TRACE_ENABLED", "on")
    monkeypatch.setattr(CFG, "LLM_USAGE_DIR", str(tmp_path / "usage"), raising=False)
    monkeypatch.setattr(
        CFG, "LLM_MEMORY_DIR", str(tmp_path / "no-memory"), raising=False
    )
    monkeypatch.setattr(
        "zrb.llm.engine.summarizer.history_summarizer.compaction_usage"
        ".get_run_llm_limiter",
        lambda: _Limiter(),
    )

    def read() -> list[dict]:
        directory = tmp_path / "usage"
        lines: list[dict] = []
        for name in sorted(os.listdir(directory)) if directory.exists() else []:
            if name.startswith("trace-"):
                with open(directory / name, encoding="utf-8") as handle:
                    lines.extend(json.loads(line) for line in handle)
        return lines

    return read


def _conversation() -> list:
    return [
        ModelRequest(parts=[UserPromptPart(content="please refactor the parser")]),
        ModelResponse(parts=[TextPart(content="done")]),
    ]


@pytest.mark.asyncio
async def test_a_compaction_traces_its_reason_and_the_size_it_left(traced, tmp_path):
    messages = _conversation()

    result = await summarize_history(
        messages,
        agent=_Agent(),
        limiter=_Limiter(),
        session_name="bold-arch-1234",
        history_dir=str(tmp_path),
        force=True,
        compaction=CompactionDetail.forced(len(messages)),
    )

    (line,) = [entry for entry in traced() if entry["stage"] == "compaction"]
    assert result is not messages
    assert line["reason"] == "forced"
    assert line["compacted"] is True
    assert line["messages_before"] == len(messages)
    assert line["messages_after"] == len(result)
    assert line["tokens_before"] > 0
    assert line["tokens_after"] > 0
    assert line["summarizer_requests"] == 1


@pytest.mark.asyncio
async def test_a_compaction_traces_with_the_limiter_it_was_given(traced, tmp_path):
    class _Flat(_Limiter):
        def count_tokens(self, content):
            return 7

    messages = _conversation()

    await summarize_history(
        messages,
        agent=_Agent(),
        limiter=_Flat(),
        session_name="bold-arch-1234",
        history_dir=str(tmp_path),
        force=True,
        compaction=CompactionDetail.forced(len(messages)),
    )

    (line,) = [entry for entry in traced() if entry["stage"] == "compaction"]
    # The ambient limiter counts text length, which would not give 7.
    assert line["tokens_before"] == 7
    assert line["tokens_after"] == 7


@pytest.mark.asyncio
async def test_a_compaction_that_changed_nothing_says_so(traced, tmp_path):
    messages = _conversation()

    await summarize_history(
        messages,
        agent=_Agent(),
        limiter=_Limiter(),
        session_name="bold-arch-1234",
        history_dir=str(tmp_path),
        compaction=CompactionDetail.forced(len(messages)),
    )

    (line,) = [entry for entry in traced() if entry["stage"] == "compaction"]
    assert line["compacted"] is False
    assert line["messages_after"] is None


@pytest.mark.asyncio
async def test_a_pruned_tool_result_traces_the_rule_and_the_tokens(traced, tmp_path):
    messages = [
        ModelRequest(
            parts=[
                ToolReturnPart(tool_name="Read", content="A" * 5000, tool_call_id="1")
            ]
        )
    ]

    await summarize_messages(
        messages,
        agent=MagicMock(),
        limiter=_Limiter(),
        message_token_threshold=500,
        conversational_token_threshold=100000,
        session_name="bold-arch-1234",
        history_dir=str(tmp_path),
    )

    (line,) = [entry for entry in traced() if entry["stage"] == "history_rewrite"]
    assert line["rule"] == "tool_result_pruner"
    assert line["tokens_before"] == 5000
    assert line["tokens_after"] < line["tokens_before"]
