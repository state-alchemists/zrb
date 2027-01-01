"""``SearchTranscript`` answers from the history directory the configuration names.

The wrapper adds nothing but the model's side of the contract, so what is checked
here is that it reaches the configured directory, that the answer carries the
session and the position a caller needs to read around a hit, and that the two
limits a result states — the window and the sources left out — arrive with it.
"""

import json
import os

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.transcript import search_transcript


def write_transcript(directory, name, messages):
    path = os.path.join(str(directory), name)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(messages, file)


def test_the_tool_answers_from_the_configured_history(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_HISTORY_DIR", str(tmp_path), raising=False)
    write_transcript(
        tmp_path,
        "one-talk.json",
        [
            {
                "parts": [
                    {
                        "content": "the pipeline stalls on rollback",
                        "part_kind": "user-prompt",
                        "timestamp": "2026-01-01T00:00:00Z",
                    }
                ],
                "timestamp": "2026-01-01T00:00:00Z",
                "kind": "request",
            }
        ],
    )

    answer = search_transcript(
        query="rollback", purpose="Recalling what a session said"
    )

    assert "one-talk #0" in answer
    assert "user @ 2026-01-01T00:00:00Z" in answer
    assert "[one-talk.json]" in answer
    assert "the pipeline stalls on rollback" in answer


def test_the_tool_says_when_nothing_matched_and_where_it_looked(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_HISTORY_DIR", str(tmp_path), raising=False)

    answer = search_transcript(
        query="rollback", purpose="Recalling what a session said"
    )

    assert "No exchange in 0 transcript(s)" in answer
    assert "verbatim/" in answer


def test_search_transcript_registers_under_its_advertised_name():
    """`SearchTranscript` resolves by its PascalCase name just like every other tool."""
    import zrb.llm.engine.agent.tool_seed  # noqa: F401 — installs the built-in seed
    from zrb.llm.contracts.shared.tool_registry import tool_registry
    from zrb.llm.contracts.shared.tool_resolver import resolve_tools_by_name

    assert search_transcript.__name__ == "SearchTranscript"
    registry = tool_registry.tools_by_name()
    assert "SearchTranscript" in registry
    resolved = resolve_tools_by_name(["SearchTranscript"], registry)
    assert len(resolved) == 1
