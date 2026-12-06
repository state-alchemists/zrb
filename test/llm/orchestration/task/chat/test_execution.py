from unittest.mock import MagicMock

from zrb.llm.orchestration.task.chat.execution import (
    ChatExecution,
    _chat_tool_surface,
)
from zrb.llm.orchestration.task.llm_task import LLMTask


class MockLLMChatTask:
    """Stand-in for `LLMChatTask`, exposing only the public surface
    `ChatExecution.get_system_prompt` reads."""

    def __init__(self, prompt_manager=None):
        self.prompt_manager = prompt_manager
        self.name = "test-task"


def test_get_system_prompt_without_prompt_manager_returns_empty_string():
    llm_chat_task = MockLLMChatTask(prompt_manager=None)
    execution = ChatExecution(llm_chat_task)

    assert execution.get_system_prompt(MagicMock()) == ""


def test_get_system_prompt_with_prompt_manager_composes_prompt():
    prompt_manager = MagicMock()
    prompt_manager.compose_prompt.return_value = lambda ctx: "composed prompt"
    llm_chat_task = MockLLMChatTask(prompt_manager=prompt_manager)
    execution = ChatExecution(llm_chat_task)

    assert execution.get_system_prompt(MagicMock()) == "composed prompt"


def _static_tool() -> str:
    """A tool every turn has."""
    return "static"


def _gated_tool() -> str:
    """A tool that exists only once its gate is on."""
    return "gated"


class _ChatToolSurface:
    """A chat task's tool surface: one always-on tool and one gated factory."""

    def __init__(self) -> None:
        self.tools = [_static_tool]
        self.enabled = False
        self.seen: list[object] = []
        self.tool_factories = [self._factory]

    def _factory(self, ctx):
        self.seen.append(ctx)
        return [_gated_tool] if self.enabled else []


def test_a_tool_that_turns_on_mid_session_arrives_on_the_next_turn():
    chat = _ChatToolSurface()
    task = LLMTask(
        name="turn",
        tools=[],
        tool_factories=[_chat_tool_surface(chat, MagicMock())],
    )

    assert task.get_all_tools(MagicMock()) == [_static_tool]

    chat.enabled = True

    assert task.get_all_tools(MagicMock()) == [_static_tool, _gated_tool]


def test_the_surface_resolves_against_the_chat_context_not_the_turn():
    chat = _ChatToolSurface()
    chat_ctx = MagicMock()
    task = LLMTask(
        name="turn",
        tools=[],
        tool_factories=[_chat_tool_surface(chat, chat_ctx)],
    )

    task.get_all_tools(MagicMock())

    assert chat.seen == [chat_ctx]
