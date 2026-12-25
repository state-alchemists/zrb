"""The idle job: queued like a turn, printed like a turn, saved like `/compress`.

Pinned on a real `BaseUI`, whose message loop is the one that runs the job.
"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.contracts.shared.agent_state import get_current_model
from zrb.llm.presentation.ui import idle_compaction
from zrb.llm.presentation.ui.idle_compaction import (
    compact_conversation,
    create_idle_compaction_job,
    run_idle_compaction,
)
from zrb.llm.presentation.ui.simple_ui_base import SimpleUI


class _RecordingUI(SimpleUI):
    """A real `BaseUI` that keeps what it wrote instead of drawing a stream."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.written: list[str] = []
        self.thinking: list[bool] = []

    def append_to_output(
        self, *values, sep=" ", end="\n", file=None, flush=False, kind="text"
    ):
        self.written.append(sep.join(str(value) for value in values) + end)

    def set_thinking(self, value: bool, repaint: bool = True) -> None:
        self.thinking.append(value)
        super().set_thinking(value, repaint)

    async def print(self, text: str, kind: str) -> None:
        self.written.append(text)

    async def get_input(self, prompt: str) -> str:
        return ""


def _history(*texts: str) -> list:
    return [ModelRequest(parts=[UserPromptPart(content=text)]) for text in texts]


def _history_manager(history: list) -> MagicMock:
    manager = MagicMock(storage_dir="/histories")
    manager.load.return_value = history
    return manager


def _ui(history: list | None = None) -> _RecordingUI:
    manager = _history_manager(_history("one", "two") if history is None else history)
    llm_task = MagicMock()
    llm_task.active_hook_manager.execute_hooks = AsyncMock(return_value=[])
    llm_task.get_conversation_name.return_value = "quiet-chat"
    llm_task.get_history_manager.return_value = manager
    ui = _RecordingUI(ctx=MagicMock(), llm_task=llm_task, history_manager=manager)
    ui.conversation_session_name = "quiet-chat"
    return ui


@pytest.fixture
def compacted(monkeypatch):
    """Stand in for the gate: *keep* says whether it hands the history back."""
    calls: list[dict] = []

    def gate(keep: bool):
        async def compact(messages, **kwargs):
            # The summarizer prints through `zrb_print`; the job must land it in
            # the transcript, not on a stderr the terminal UI draws over.
            zrb_print("  Summarizing the quiet chat.", plain=True)
            calls.append({"messages": messages, **kwargs, "model": get_current_model()})
            return messages if keep else messages[-1:]

        monkeypatch.setattr(idle_compaction, "compact_idle_history", compact)
        return calls

    return gate


@pytest.mark.asyncio
async def test_the_job_compacts_and_saves_the_conversation_the_ui_holds(compacted):
    calls = compacted(keep=False)
    history = _history("one", "two", "three")
    ui = _ui(history)
    ui.model = "openai:the-session-model"
    manager = ui.llm_task.get_history_manager.return_value

    await run_idle_compaction(ui, ui.llm_task)

    (call,) = calls
    assert call["messages"] is history
    assert call["session_name"] == "quiet-chat"
    assert call["history_dir"] == "/histories"
    # Bound as `/compress` binds it: the summary is the conversation's model's.
    assert call["model"] == "openai:the-session-model"
    manager.update.assert_called_once_with("quiet-chat", history[-1:])
    manager.save.assert_called_once_with("quiet-chat")
    written = "".join(ui.written)
    assert "Summarizing the quiet chat." in written
    assert "compressed while the chat was quiet" in written
    assert ui.thinking == [True, False]


@pytest.mark.asyncio
async def test_a_history_below_the_gate_is_neither_saved_nor_announced(compacted):
    compacted(keep=True)
    ui = _ui()
    manager = ui.llm_task.get_history_manager.return_value

    await run_idle_compaction(ui, ui.llm_task)

    manager.save.assert_not_called()
    assert "compressed" not in "".join(ui.written)
    assert ui.thinking == [True, False]


@pytest.mark.asyncio
async def test_a_compaction_forgets_the_stale_context_size(compacted):
    compacted(keep=False)
    ui = _ui()
    reset_context_usage = MagicMock()
    setattr(ui, "reset_context_usage", reset_context_usage)

    reply = await compact_conversation(
        ui, ui.llm_task.get_history_manager.return_value, "quiet-chat"
    )

    assert "compressed" in reply
    reset_context_usage.assert_called_once_with()


@pytest.mark.asyncio
async def test_an_empty_conversation_is_not_offered_to_the_summarizer(compacted):
    calls = compacted(keep=False)
    ui = _ui(history=[])

    reply = await compact_conversation(
        ui, ui.llm_task.get_history_manager.return_value, "new-chat"
    )

    assert reply == ""
    assert calls == []


@pytest.mark.asyncio
async def test_a_ui_with_no_task_has_nothing_to_compact(compacted):
    calls = compacted(keep=False)

    await run_idle_compaction(_ui(), None)

    assert calls == []


@pytest.mark.asyncio
async def test_the_message_loop_runs_the_job_once_the_chat_is_quiet(
    compacted, monkeypatch
):
    calls = compacted(keep=True)
    monkeypatch.setattr(
        CFG, "LLM_IDLE_COMPACTION_DELAY_MINUTES", 0.05 / 60, raising=False
    )
    ui = _ui()
    ui.message_queue.last_turn_finished_at = time.monotonic()

    loop = asyncio.create_task(ui.process_messages_loop())
    for _ in range(100):
        if calls:
            break
        await asyncio.sleep(0.02)
    loop.cancel()
    await asyncio.wait({loop}, timeout=1)

    assert len(calls) == 1


def test_the_job_is_no_message_a_paste_could_merge_into():
    job = create_idle_compaction_job(_ui())

    assert job.kind == "compact"
    assert not job.is_editable


@pytest.mark.asyncio
async def test_the_job_fires_idle_before_it_compacts(compacted):
    """Hooks holding work for later (the reviewer's waiting turns) get the quiet spell."""
    order: list[str] = []
    calls = compacted(keep=True)
    ui = _ui()
    fire = ui.llm_task.active_hook_manager.execute_hooks

    async def record_fire(event, payload):
        order.append(f"fire {event.value} {len(calls)}")
        return []

    fire.side_effect = record_fire

    await run_idle_compaction(ui, ui.llm_task)

    assert order == ["fire Idle 0"]
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_the_conversations_model_reaches_readers_of_an_enclosing_run_scope(
    compacted,
):
    """The scope speaks first when one is bound, so the conversation's `/model`
    choice must be rebound on it beside the variable."""
    from dataclasses import replace

    from zrb.llm.contracts.shared.agent_state import (
        UNBOUND_PARENT_RUN,
        current_run_scope,
    )
    from zrb.util.contextvar_scope import scoped

    calls = compacted(keep=True)
    ui = _ui()
    ui.model = "openai:the-session-model"
    enclosing = replace(UNBOUND_PARENT_RUN, model="the-runs-model")

    with scoped(current_run_scope, enclosing):
        await run_idle_compaction(ui, ui.llm_task)
        assert get_current_model() == "the-runs-model"

    assert [call["model"] for call in calls] == ["openai:the-session-model"]
