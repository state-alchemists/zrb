"""Integration tests for LLMTask: the execution path and its run_agent /
create_agent / summarize_history seams (all patched at this module path).

Pure builder/property unit tests live in ``test_building.py`` and
history/recovery unit tests live in ``test_history.py``.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.context.shared_context import SharedContext
from zrb.llm.contracts.shared.agent_state import get_current_small_model
from zrb.llm.contracts.util.spoken_reply import SpokenReply
from zrb.llm.orchestration.task.chat.task import LLMChatTask
from zrb.llm.orchestration.task.llm_task import LLMTask
from zrb.llm.presentation.ui.fallback.std_ui import StdUI
from zrb.session.session import Session


@pytest.fixture
def shared_ctx():
    return SharedContext()


@pytest.fixture
def session(shared_ctx):
    session = Session(shared_ctx=shared_ctx, state_logger=MagicMock())
    return session


class TestLLMTaskExecution:
    """Test LLMTask using only public methods, verifying behavior via orchestrator mocks."""

    @pytest.mark.asyncio
    async def test_llm_task_passes_tools_to_agent(self, session):
        tool = MagicMock()
        task = LLMTask(name="test-task", message="hello")
        task.append_tool(tool)

        with (
            patch(
                "zrb.llm.orchestration.task.llm_task.create_agent"
            ) as mock_create_agent,
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):

            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

            args, kwargs = mock_create_agent.call_args
            assert tool in kwargs["tools"]

    @pytest.mark.asyncio
    async def test_structured_reply_is_the_output_type_of_the_speech_task(
        self, session
    ):
        """The task `enable_speech` speaks for answers in two fields; its inner
        turn copies the flag, so this is the one call that selects the model."""
        task = LLMTask(name="test-task", message="hello")
        task.has_structured_speech_reply = True

        with (
            patch(
                "zrb.llm.orchestration.task.llm_task.create_agent"
            ) as mock_create_agent,
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

            args, kwargs = mock_create_agent.call_args
            assert kwargs["output_type"] is SpokenReply

    @pytest.mark.asyncio
    async def test_a_cloud_model_that_ignores_the_ask_may_answer_in_text(self, session):
        """The cloud tier takes a forced call and ignores it, so text is a legal
        answer beside the shape there: the reply is read rather than generated a
        second time. On a model that obeys the ask the shape stands alone."""
        task = LLMTask(name="cloud-task", message="hello")
        task.has_structured_speech_reply = True

        with (
            patch.object(
                LLMTask, "get_model", return_value="ollama:deepseek-v4.1-flash:cloud"
            ),
            patch(
                "zrb.llm.orchestration.task.llm_task.create_agent"
            ) as mock_create_agent,
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

            args, kwargs = mock_create_agent.call_args
            assert kwargs["output_type"] == SpokenReply | str

    @pytest.mark.asyncio
    async def test_the_speech_getter_is_read_when_the_agent_is_built(self, session):
        """The getter exists so a setting changed after import still counts;
        it is read at agent build, not cached on the task."""
        task = LLMTask(name="speech-task", message="hello")
        task.structured_speech_reply_getter = lambda: True

        with (
            patch(
                "zrb.llm.orchestration.task.llm_task.create_agent"
            ) as mock_create_agent,
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

            args, kwargs = mock_create_agent.call_args
            assert kwargs["output_type"] is SpokenReply

    @pytest.mark.asyncio
    async def test_a_delegated_task_keeps_the_text_answer(self, session):
        """A delegated task is never the one `enable_speech` was called on, so
        it has no getter and cannot put speech fields in its tool result."""
        task = LLMTask(name="delegated", message="hello")

        with (
            patch(
                "zrb.llm.orchestration.task.llm_task.create_agent"
            ) as mock_create_agent,
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

            args, kwargs = mock_create_agent.call_args
            assert kwargs["output_type"] is str

    @pytest.mark.asyncio
    async def test_a_task_with_its_own_skip_decision_still_registers_its_map(
        self, session
    ):
        """`dynamic_yolo` must still register the map the cascade reads.

        A bare task that only hands its callback over registers no capability
        map, so a deferred `Edit` is looked up as UNKNOWN and the later
        `*:allow` answers for a write the user had gated (ADR-0113).
        """

        def decision(tool_def=None, args=None):
            return True

        task = LLMTask(name="test-task", message="hello", dynamic_yolo=decision)

        with (
            patch(
                "zrb.llm.orchestration.task.llm_execution.resolve_skip_approval"
            ) as resolve,
            patch("zrb.llm.orchestration.task.llm_task.create_agent"),
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

        # The decision is handed to the shared resolver, which registers the
        # map first and then wraps it — never passed to the agent as it is.
        assert resolve.call_args.args[3] is decision

    @pytest.mark.asyncio
    async def test_llm_task_resolves_toolset_factories_once(self, session):
        """Toolset factories run once per execution and the same instances go
        to the agent."""
        factory_calls = []

        def toolset_factory(ctx):
            toolset = MagicMock()
            del toolset.__aenter__  # plain toolset: no async context to enter
            factory_calls.append(toolset)
            return toolset

        task = LLMTask(name="test-task", message="hello")
        task.append_toolset_factory(toolset_factory)

        with (
            patch(
                "zrb.llm.orchestration.task.llm_task.create_agent"
            ) as mock_create_agent,
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

            assert len(factory_calls) == 1
            _args, kwargs = mock_create_agent.call_args
            assert kwargs["toolsets"] == factory_calls

    @pytest.mark.asyncio
    async def test_llm_task_passes_ui_to_run_agent(self, session):
        ui = MagicMock()
        task = LLMTask(name="test-task", message="hello")
        task.set_ui(ui)

        with (
            patch("zrb.llm.orchestration.task.llm_task.create_agent"),
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):

            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

            args, kwargs = mock_run_agent.call_args
            assert kwargs["ui"] == [ui]

    @pytest.mark.asyncio
    async def test_llm_task_passes_stream_observers_to_run_agent(self, session):
        first, second, dropped = MagicMock(), MagicMock(), MagicMock()
        task = LLMTask(name="test-task", message="hello")
        task.append_stream_observer(second, dropped)
        task.prepend_stream_observer(first)
        task.remove_stream_observer(dropped)
        task.remove_stream_observer(dropped)  # absent: a no-op

        with (
            patch("zrb.llm.orchestration.task.llm_task.create_agent"),
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

            _args, kwargs = mock_run_agent.call_args
            assert kwargs["stream_observers"] == [first, second]

    @pytest.mark.asyncio
    async def test_model_getter_is_called_with_base_model(self, session):
        received = []

        def getter(m):
            received.append(m)
            return "overridden-model"

        task = LLMTask(name="test-task", message="hello", model_getter=getter)

        with (
            patch(
                "zrb.llm.orchestration.task.llm_task.create_agent"
            ) as mock_create_agent,
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

        assert len(received) == 1
        _, kwargs = mock_create_agent.call_args
        assert kwargs["model"] == "overridden-model"

    @pytest.mark.asyncio
    async def test_model_renderer_transforms_model_passed_to_agent(self, session):
        sentinel = MagicMock()

        def renderer(_m):
            return sentinel

        task = LLMTask(
            name="test-task",
            message="hello",
            model="base-model",
            model_renderer=renderer,
        )

        with (
            patch(
                "zrb.llm.orchestration.task.llm_task.create_agent"
            ) as mock_create_agent,
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

        _, kwargs = mock_create_agent.call_args
        assert kwargs["model"] is sentinel

    @pytest.mark.asyncio
    async def test_model_getter_result_updates_ui_model(self, session):
        ui = MagicMock()
        ui.session.model = "original-model"

        task = LLMTask(
            name="test-task",
            message="hello",
            model_getter=lambda m: "updated-by-getter",
        )
        task.set_ui(ui)

        with (
            patch("zrb.llm.orchestration.task.llm_task.create_agent"),
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

        assert ui.session.model == "updated-by-getter"

    @pytest.mark.asyncio
    async def test_getter_then_renderer_pipeline(self, session):
        sentinel = MagicMock()
        task = LLMTask(
            name="test-task",
            message="hello",
            model_getter=lambda m: "getter-result",
            model_renderer=lambda m: sentinel,
        )

        with (
            patch(
                "zrb.llm.orchestration.task.llm_task.create_agent"
            ) as mock_create_agent,
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):
            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

        _, kwargs = mock_create_agent.call_args
        assert kwargs["model"] is sentinel

    @pytest.mark.asyncio
    async def test_llm_task_summarization_behavior(self, session):
        task = LLMTask(
            name="test-task", message="summarize", summarize_commands=["summarize"]
        )

        with patch(
            "zrb.llm.orchestration.task.llm_task.summarize_history",
            new_callable=AsyncMock,
        ) as mock_summarize:
            mock_summarize.return_value = [MagicMock()]
            result = await task.async_run(session)

            assert result == "Conversation history compressed."
            mock_summarize.assert_called_once()

    @pytest.mark.asyncio
    async def test_llm_task_reports_a_compaction_that_changed_nothing(self, session):
        """A summarize command that got the history back unchanged says so.

        The failure this catches: every chunk's call failed, the summarizer
        handed the history back untouched, and the turn answered "compressed".
        The transcript is the same size either way, so that line was the only
        evidence the user had, and it was false.
        """
        task = LLMTask(
            name="test-task", message="summarize", summarize_commands=["summarize"]
        )

        with patch(
            "zrb.llm.orchestration.task.llm_task.summarize_history",
            new_callable=AsyncMock,
        ) as mock_summarize:
            mock_summarize.side_effect = lambda history, **_: history
            result = await task.async_run(session)

            assert "not compressed" in result.lower()

    @pytest.mark.asyncio
    async def test_llm_task_adds_tool_factory_behavior(self, session):
        tool = MagicMock()
        factory = MagicMock(return_value=tool)
        task = LLMTask(name="test-task", message="hello")
        task.append_tool_factory(factory)

        with (
            patch("zrb.llm.orchestration.task.llm_task.create_agent"),
            patch(
                "zrb.llm.orchestration.task.llm_task.run_agent", new_callable=AsyncMock
            ) as mock_run_agent,
        ):

            mock_run_agent.return_value = ("Response", [])
            await task.async_run(session)

            factory.assert_called_once()


@pytest.mark.parametrize("task_class", [LLMTask, LLMChatTask])
def test_stream_observer_surface_matches_and_copies_the_given_list(task_class):
    """Both tasks expose the same stream-observer surface (ADR-0092), and
    neither keeps a reference to the list `set_stream_observers` is handed."""
    task = task_class(name="t")
    first, second = MagicMock(), MagicMock()

    given = [first]
    task.set_stream_observers(given)
    given.append(second)
    assert task.stream_observers == [first]

    task.set_stream_observers([second])

    task.append_stream_observer(first)
    task.prepend_stream_observer(first)
    task.remove_stream_observer(first)
    assert task.stream_observers == [second, first]


@pytest.mark.asyncio
async def test_compress_publishes_the_sessions_small_model(session):
    """`/compress` publishes the session's model overrides for the summarizer."""
    ui = StdUI()
    ui.small_model = "openai:session-small"
    task = LLMTask(
        name="compress-task",
        message="/compress",
        summarize_commands=["/compress"],
        ui=ui,
    )
    seen: list = []

    async def fake_summarize(messages, **kwargs):
        seen.append(get_current_small_model())
        return messages

    with patch(
        "zrb.llm.orchestration.task.llm_task.summarize_history", new=fake_summarize
    ):
        await task.async_run(session)

    assert seen == ["openai:session-small"]


@pytest.mark.asyncio
async def test_compress_publishes_nothing_without_a_session_choice(session):
    """No `/model small` in the session: nothing is bound, so the resolver's own
    chain — and its `CFG` fallback — is left to decide."""
    task = LLMTask(
        name="compress-task",
        message="/compress",
        summarize_commands=["/compress"],
        ui=StdUI(),
    )
    seen: list = []

    async def fake_summarize(messages, **kwargs):
        seen.append(get_current_small_model())
        return messages

    with patch(
        "zrb.llm.orchestration.task.llm_task.summarize_history", new=fake_summarize
    ):
        await task.async_run(session)

    assert seen == [None]


@pytest.mark.asyncio
async def test_compress_hides_the_stale_context_size(session):
    """`/compress` shrinks the window, so each UI drops its context size."""
    ui = StdUI()
    reset_context_usage = MagicMock()
    setattr(ui, "reset_context_usage", reset_context_usage)
    task = LLMTask(
        name="compress-task",
        message="/compress",
        summarize_commands=["/compress"],
        ui=ui,
    )

    async def fake_summarize(messages, **kwargs):
        return messages

    with patch(
        "zrb.llm.orchestration.task.llm_task.summarize_history", new=fake_summarize
    ):
        await task.async_run(session)

    reset_context_usage.assert_called_once_with()
