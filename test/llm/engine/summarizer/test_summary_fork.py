"""A compaction continues the conversation's last request, or quotes the history.

The turn is built by zrb's own `create_agent` against a fake OpenAI-compatible
endpoint, and the tests read the JSON bodies it receives: a fork must reach the
wire as the turn's request, extended, and anything else must not change.
"""

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart

from zrb.config.config import CFG
from zrb.llm.contracts.shared.agent_state import override_run_scope
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.contracts.shared.request_snapshot import RecordRequest, remember_request
from zrb.llm.engine.agent.common import create_agent
from zrb.llm.engine.summarizer import compact_idle_history
from zrb.llm.engine.summarizer.history_summarizer import (
    create_summarizer_history_processor,
    summarize_history,
    summary_flow,
)
from zrb.util.contextvar_scope import scoped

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


def _quoted_history_ask(body: dict) -> str:
    """The user message a summary written without a fork was asked with."""
    return body["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_a_summarizer_on_another_model_quotes_the_history(
    openai_endpoint, stores
):
    """A cache belongs to one model: another model's summary cannot fork it, and
    still writes its summary from the history quoted as text."""
    endpoint = openai_endpoint(
        [{"content": "The parser is fixed."}, {"content": SNAPSHOT}]
    )
    history = await _turn(endpoint, "Fix the parser in fork test two.")

    result = await _compact(
        endpoint, history, stores, model="other", session="quotes-for-a-model"
    )

    assert len(endpoint.bodies) == 2
    assert "tools" not in endpoint.bodies[1]
    assert "Fix the parser in fork test two." in _quoted_history_ask(endpoint.bodies[1])
    assert "parser fixed" in str(result[0])


@pytest.mark.asyncio
async def test_a_history_no_request_sent_is_quoted(openai_endpoint, stores):
    """A history that moved past the request is not the conversation it sent, so
    it is summarized from its own text rather than left uncompacted."""
    endpoint = openai_endpoint(
        [{"content": "The parser is fixed."}, {"content": SNAPSHOT}]
    )
    history = await _turn(endpoint, "Fix the parser in fork test three.")
    edited = [*history[:-1], history[0]]

    result = await _compact(endpoint, edited, stores, session="quotes-for-a-history")

    assert len(endpoint.bodies) == 2
    assert "parser fixed" in str(result[0])


@pytest.mark.asyncio
async def test_a_refused_fork_falls_back_to_the_quoted_history(openai_endpoint, stores):
    endpoint = openai_endpoint(
        [{"content": "The parser is fixed."}, 400, {"content": SNAPSHOT}]
    )
    history = await _turn(endpoint, "Fix the parser in fork test four.")

    result = await _compact(endpoint, history, stores)

    assert "tools" in endpoint.bodies[1]
    assert "tools" not in endpoint.bodies[2]
    assert "parser fixed" in str(result[0])


@pytest.mark.asyncio
async def test_a_compress_with_nothing_to_fork_runs_at_once(openai_endpoint, stores):
    """`/compress` on a history no request sent yet does not wait for one."""
    endpoint = openai_endpoint([{"content": SNAPSHOT}])
    loaded = [ModelRequest(parts=[UserPromptPart(content="Loaded from disk.")])]

    result = await _compact(endpoint, loaded, stores)

    assert len(endpoint.bodies) == 1
    assert "Loaded from disk." in _quoted_history_ask(endpoint.bodies[0])
    assert "parser fixed" in str(result[0])


def _words(label: str, count: int) -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=f"{label} " + "word " * count)])


@pytest.mark.asyncio
async def test_a_quoted_history_that_fits_goes_out_in_one_call(openai_endpoint):
    from zrb.llm.engine.summarizer.text_summarizer import summarize_by_reading

    endpoint = openai_endpoint([{"content": SNAPSHOT}])

    summary = await summarize_by_reading(
        [_words("first", 20), _words("second", 20)],
        _summarizer(endpoint),
        _Limiter(),
        budget=1_000,
    )

    assert summary == SNAPSHOT
    assert len(endpoint.bodies) == 1
    ask = _quoted_history_ask(endpoint.bodies[0])
    assert "first" in ask and "second" in ask


@pytest.mark.asyncio
async def test_a_longer_history_is_summarized_in_order_carrying_the_snapshot(
    openai_endpoint,
):
    from zrb.llm.engine.summarizer.text_summarizer import summarize_by_reading

    carried = "<state_snapshot>carried</state_snapshot>"
    endpoint = openai_endpoint([{"content": carried}, {"content": SNAPSHOT}])
    # 301 tokens a message: six fit a call at a 2,000 budget, so two calls.
    messages = [_words(f"part{i}", 240) for i in range(10)]

    summary = await summarize_by_reading(
        messages, _summarizer(endpoint), _Limiter(), budget=2_000
    )

    asks = [_quoted_history_ask(body) for body in endpoint.bodies]
    assert summary == SNAPSHOT
    assert len(asks) == 2
    assert "part0" in asks[0] and "carried" not in asks[0]
    assert "carried" in asks[1] and "part6" in asks[1] and "part0" not in asks[1]
    assert "part9" in asks[1]
    assert all(_Limiter().count_tokens(ask) <= 2_000 for ask in asks)


@pytest.mark.asyncio
async def test_a_snapshot_longer_than_its_share_is_cut_so_no_call_overruns(
    openai_endpoint,
):
    from zrb.llm.engine.summarizer.text_summarizer import summarize_by_reading

    bloated = (
        "<state_snapshot>" + "keep " * 1_500 + "</state_snapshot>"
    )  # ~1,900 tokens
    endpoint = openai_endpoint(
        [{"content": bloated}, {"content": bloated}, {"content": SNAPSHOT}]
    )
    messages = [_words(f"part{i}", 240) for i in range(14)]

    await summarize_by_reading(
        messages, _summarizer(endpoint), _Limiter(), budget=2_000
    )

    asks = [_quoted_history_ask(body) for body in endpoint.bodies]
    assert len(asks) == 3
    assert all(_Limiter().count_tokens(ask) <= 2_000 for ask in asks)
    assert "part13" in asks[-1]


@pytest.mark.asyncio
async def test_one_message_past_the_budget_is_clipped_not_sent_whole(openai_endpoint):
    from zrb.llm.engine.summarizer.text_summarizer import summarize_by_reading

    endpoint = openai_endpoint([{"content": SNAPSHOT}])
    huge = ModelRequest(
        parts=[UserPromptPart(content="BEGIN " + "z" * 40_000 + " END")]
    )

    await summarize_by_reading([huge], _summarizer(endpoint), _Limiter(), budget=400)

    ask = _quoted_history_ask(endpoint.bodies[0])
    assert "BEGIN" in ask and "END" in ask and "tokens clipped" in ask
    assert _Limiter().count_tokens(ask) <= 400


@pytest.mark.asyncio
async def test_the_summarizers_own_instructions_come_off_the_quoted_budget(
    openai_endpoint, monkeypatch
):
    from zrb.llm.engine.summarizer.history_summarizer import summary_fitting

    captured = {}

    async def fake(messages, agent, limiter, budget, spent=None):
        captured["budget"] = budget
        return SNAPSHOT

    monkeypatch.setattr(summary_fitting, "summarize_by_reading", fake)
    agent = create_agent(
        model=openai_endpoint([]).model(),
        system_prompt="You summarize conversations.",
        resolve_model=False,
    )

    await summary_fitting.write_standalone_summary(
        [_words("only", 20)], agent, _Limiter(), 40_000, None
    )

    own = _Limiter().count_tokens(get_prompt("conversational_summarizer"))
    assert captured["budget"] == 36_000 - own


@pytest.mark.asyncio
async def test_a_history_over_eight_chunks_is_summarized_whole(openai_endpoint):
    from zrb.llm.engine.summarizer.text_summarizer import summarize_by_reading

    endpoint = openai_endpoint([{"content": SNAPSHOT}] * 7)
    # 301 tokens a message, six to a call at a 2,000 budget: seven calls.
    messages = [_words(f"part{i:02d}", 240) for i in range(40)]

    await summarize_by_reading(
        messages, _summarizer(endpoint), _Limiter(), budget=2_000
    )

    asks = [_quoted_history_ask(body) for body in endpoint.bodies]
    assert len(asks) == 7
    assert "part00" in asks[0] and "part39" in asks[-1]
    assert all("part%02d" % i in "".join(asks) for i in range(40))


@pytest.mark.asyncio
async def test_a_window_the_prompt_fills_sends_no_request(openai_endpoint):
    from zrb.llm.engine.summarizer.history_summarizer import summary_fitting

    endpoint = openai_endpoint([])
    history = [_words("only", 20)]

    with pytest.raises(ValueError, match="no request can be sent"):
        await summary_fitting.write_standalone_summary(
            history, _summarizer(endpoint), _Limiter(), 1_000, None
        )

    assert endpoint.bodies == []


@pytest.mark.asyncio
async def test_every_request_fits_the_budget_with_its_separators_counted(
    openai_endpoint,
):
    from zrb.llm.engine.summarizer.text_summarizer import summarize_by_reading

    # 100 tokens a message: with separators counted, nineteen fit a 2,000 budget
    # where a sum of the parts alone would admit twenty.
    messages = [
        ModelRequest(parts=[UserPromptPart(content="w" * 390)]) for _ in range(60)
    ]
    endpoint = openai_endpoint([{"content": SNAPSHOT}] * 6)

    await summarize_by_reading(
        messages, _summarizer(endpoint), _Limiter(), budget=2_000
    )

    asks = [_quoted_history_ask(body) for body in endpoint.bodies]
    assert len(asks) >= 3
    assert all(_Limiter().count_tokens(ask) <= 2_000 for ask in asks)


class _HeavyMessageLimiter(_Limiter):
    """Every message weighs more than the kept tail's 12,000-token ceiling, so
    the split keeps only the newest and the summary has the rest to replace."""

    def count_tokens(self, content):
        if isinstance(content, str):
            return super().count_tokens(content)
        if isinstance(content, list):
            return 15_000 * len(content)
        return 15_000


@pytest.mark.asyncio
async def test_an_idle_compaction_forks_the_last_turn(
    openai_endpoint, tool_call_answer, stores, monkeypatch
):
    """Compacting while the chat is quiet pays only if it reads the cache: the
    summary goes out as the turn's own request, extended, on the conversation's
    model, which is what the idle job binds."""
    endpoint = openai_endpoint(
        [
            tool_call_answer("Read", {"path": "parser.py"}),
            {"content": "The parser is fixed."},
            {"content": SNAPSHOT},
        ]
    )
    monkeypatch.setenv("ZRB_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD", "100000")
    history = await _turn(endpoint, "Fix the parser while the chat goes quiet.")

    with override_run_scope(model=endpoint.model()):
        result = await compact_idle_history(
            history,
            limiter=_HeavyMessageLimiter(),
            threshold_ratio=0,
            session_name="quiet-arch-1234",
            history_dir=str(stores),
        )

    turn, forked = endpoint.bodies[1], endpoint.bodies[2]
    assert forked["tools"] == turn["tools"]
    assert forked["messages"][: len(turn["messages"])] == turn["messages"]
    assert "parser fixed" in str(result[0])
