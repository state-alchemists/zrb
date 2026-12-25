"""With the turn trace on, a run, its hooks and its retries each leave a line,
and every line of one turn carries the same turn id."""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.run.retry_loop import RetryState, handle_stream_error
from zrb.llm.engine.agent.run.runner import run_agent
from zrb.llm.orchestration.task.llm_task import LLMTask
from zrb.session.session import Session


@pytest.fixture
def traced(tmp_path, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_TRACE_ENABLED", "on")
    monkeypatch.setenv("ZRB_LLM_USAGE_DIR", str(tmp_path))

    def read() -> list[dict]:
        lines: list[dict] = []
        for name in sorted(os.listdir(tmp_path)):
            if name.startswith("trace-"):
                with open(tmp_path / name, encoding="utf-8") as handle:
                    lines.extend(json.loads(line) for line in handle)
        return lines

    return read


async def _run(manager: HookManager | None = None) -> None:
    agent = MagicMock()
    result = MagicMock()
    result.output = "done"
    result.all_messages.return_value = []

    async def fake_run(*args, **kwargs):
        handler = kwargs.pop("event_stream_handler", None)

        async def events():
            return
            yield  # pragma: no cover

        if handler is not None:
            await handler(MagicMock(), events())
        return result

    agent.run = fake_run
    await run_agent(
        agent=agent,
        message="Hi",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )


@pytest.mark.asyncio
async def test_a_turn_traces_its_start_its_round_and_its_end(traced):
    await _run()

    lines = traced()
    stages = [line["stage"] for line in lines]
    assert stages.index("turn_start") < stages.index("round") < stages.index("turn_end")
    assert lines[stages.index("turn_end")]["outcome"] == "finished"
    turns = {line["turn"] for line in lines if line["stage"] != "model_resolve"}
    assert len(turns) == 1 and turns != {""}


@pytest.mark.asyncio
async def test_a_hook_traces_its_event_name_duration_and_outcome(traced):
    manager = HookManager(search_dirs=[])

    async def blocker(context: HookContext) -> HookResult:
        return HookResult.block("not yet")

    async def quiet(context: HookContext) -> HookResult:
        return HookResult(success=True)

    manager.add_hook(blocker, events=[HookEvent.STOP])
    manager.add_hook(quiet, events=[HookEvent.SESSION_START])

    await manager.execute_hooks(HookEvent.STOP, {})
    await manager.execute_hooks(HookEvent.SESSION_START, {})

    hooks = [line for line in traced() if line["stage"] == "hook"]
    assert [(h["event"], h["outcome"]) for h in hooks] == [
        ("Stop", "blocked"),
        ("SessionStart", "none"),
    ]
    assert hooks[0]["hook"] == "blocker"
    assert hooks[0]["duration_ms"] >= 0


@pytest.mark.asyncio
async def test_a_retry_traces_the_strategy_and_the_history_it_left(traced):
    state = RetryState(context_retry_count=0, max_context_retries=2)

    with patch(
        "zrb.llm.engine.agent.run.retry_loop.drop_oldest_turn",
        return_value=["turn2_user"],
    ):
        await handle_stream_error(
            state,
            Exception("Prompt too long"),
            ["turn1_user", "turn1_model", "turn2_user"],
            "hello",
            [],
            MagicMock(),
        )

    (line,) = [entry for entry in traced() if entry["stage"] == "retry"]
    assert line["strategy"] == "with_pruned_history"
    assert line["will_retry"] is True
    assert (line["history_before"], line["history_after"]) == (3, 1)
    assert line["error"] == "Exception"


@pytest.mark.asyncio
async def test_a_transient_retry_traces_without_the_error_text(traced):
    state = RetryState(transient_retry_count=0, max_transient_retries=2)
    exc = Exception("secret prompt echoed by the provider")
    exc.status_code = 429

    with patch("asyncio.sleep", new_callable=AsyncMock):
        await handle_stream_error(state, exc, ["m"], "hello", [], MagicMock())

    (line,) = [entry for entry in traced() if entry["stage"] == "retry"]
    assert line["strategy"] == "transient"
    assert line["status"] == 429
    assert "secret" not in json.dumps(line)


@pytest.mark.asyncio
async def test_with_the_trace_off_a_run_writes_no_trace_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_USAGE_DIR", str(tmp_path))

    await _run()

    assert not [name for name in os.listdir(tmp_path) if name.startswith("trace-")]


@pytest.mark.asyncio
async def test_a_tasks_model_resolve_line_carries_its_turns_id(traced):
    """The agent is built, and its model resolved, before the run starts; the
    line must still join to the `turn_start` of the turn it was built for."""
    agent = MagicMock()
    result = MagicMock()
    result.output = "done"
    result.all_messages.return_value = []

    async def fake_run(*args, **kwargs):
        return result

    agent.run = fake_run
    task = LLMTask(name="trace-task", message="hello")
    session = Session(shared_ctx=SharedContext(), state_logger=MagicMock())

    with patch("zrb.llm.orchestration.task.llm_task.create_agent", return_value=agent):
        await task.async_run(session)

    lines = traced()
    resolve = [line for line in lines if line["stage"] == "model_resolve"]
    start = [line for line in lines if line["stage"] == "turn_start"]
    assert len(start) == 1 and start[0]["turn"] != ""
    assert resolve and {line["turn"] for line in resolve} == {start[0]["turn"]}


@pytest.mark.asyncio
async def test_a_forced_compaction_runs_under_its_turns_id():
    """`/compress` is handled inside the task's turn, so the compaction it
    traces must carry that turn's id rather than an empty one."""
    from zrb.llm.contracts.shared.agent_state import get_current_turn_id

    seen: list[str] = []

    async def fake_forced_summarization(**kwargs):
        seen.append(get_current_turn_id())
        return "compacted"

    task = LLMTask(name="trace-task", message="/compress")
    session = Session(shared_ctx=SharedContext(), state_logger=MagicMock())

    with patch(
        "zrb.llm.orchestration.task.llm_execution.handle_forced_summarization",
        side_effect=fake_forced_summarization,
    ):
        await task.async_run(session)

    assert seen and seen[0] != ""


@pytest.mark.asyncio
async def test_a_task_turn_inside_a_run_reads_its_own_turn_id():
    """A task started from inside a run mints its turn's id; readers go through
    the enclosing `RunScope`, so the id must be rebound there too or they would
    answer with the enclosing run's."""
    from dataclasses import replace

    from zrb.llm.contracts.shared.agent_state import (
        UNBOUND_PARENT_RUN,
        current_run_scope,
        get_current_turn_id,
    )
    from zrb.util.contextvar_scope import scoped

    seen: list[str] = []

    async def fake_forced_summarization(**kwargs):
        seen.append(get_current_turn_id())
        return "compacted"

    task = LLMTask(name="trace-task", message="/compress")
    session = Session(shared_ctx=SharedContext(), state_logger=MagicMock())
    enclosing = replace(UNBOUND_PARENT_RUN, turn_id="enclosing-turn")

    with (
        scoped(current_run_scope, enclosing),
        patch(
            "zrb.llm.orchestration.task.llm_execution.handle_forced_summarization",
            side_effect=fake_forced_summarization,
        ),
    ):
        await task.async_run(session)
        assert get_current_turn_id() == "enclosing-turn"

    assert seen and seen[0] not in ("", "enclosing-turn")
