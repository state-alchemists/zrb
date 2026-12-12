"""A persona swap replaces the whole tool surface, its factories included.

The chat's tools reach the inner task as a factory (`_chat_tool_surface`), so a
swap that replaced only the static list would let the main agent's tools arrive
beside the sub-agent's.
"""

from unittest.mock import MagicMock

from zrb.llm.orchestration.subagent.manager.manager import sub_agent_manager
from zrb.llm.orchestration.task.chat.execution import _chat_tool_surface
from zrb.llm.orchestration.task.llm_task import LLMTask


def _chat_tool() -> str:
    """A tool the main agent always has."""
    return "chat"


def _subagent_tool() -> str:
    """A tool only the delegated sub-agent has."""
    return "subagent"


class _ChatTask:
    """The chat task's tool surface: one tool from a factory, none static."""

    def __init__(self) -> None:
        self.tools: list = []
        self.tool_factories = [lambda ctx: [_chat_tool]]


def test_a_persona_swap_takes_the_chat_factories_with_it(base_ui, monkeypatch):
    chat = _ChatTask()
    surface = _chat_tool_surface(chat, MagicMock())
    base_ui.llm_task = LLMTask(name="turn", tools=[], tool_factories=[surface])
    definition = MagicMock(agent_instance=None, agent_factory=None)
    monkeypatch.setattr(
        sub_agent_manager, "get_agent_definition", lambda name: definition
    )
    monkeypatch.setattr(
        sub_agent_manager,
        "resolve_agent_build",
        lambda definition, ctx=None, yolo=None: MagicMock(
            tools=[_subagent_tool],
            toolsets=[],
            system_prompt="",
            model=base_ui.model,
        ),
    )

    base_ui.apply_persona_for_session("chat-sub-helper-deadbeef")

    assert base_ui.llm_task.tools == [_subagent_tool]
    assert base_ui.llm_task.tool_factories == []
    assert base_ui.llm_task.get_all_tools(MagicMock()) == [_subagent_tool]


def test_going_back_to_the_main_agent_brings_the_factories_back(base_ui, monkeypatch):
    chat = _ChatTask()
    surface = _chat_tool_surface(chat, MagicMock())
    base_ui.llm_task = LLMTask(name="turn", tools=[], tool_factories=[surface])
    monkeypatch.setattr(
        sub_agent_manager,
        "get_agent_definition",
        lambda name: MagicMock(agent_instance=None, agent_factory=None),
    )
    monkeypatch.setattr(
        sub_agent_manager,
        "resolve_agent_build",
        lambda definition, ctx=None, yolo=None: MagicMock(
            tools=[_subagent_tool],
            toolsets=[],
            system_prompt="",
            model=base_ui.model,
        ),
    )

    base_ui.apply_persona_for_session("chat-sub-helper-deadbeef")
    base_ui.apply_persona_for_session("chat-session")

    assert base_ui.llm_task.tools == []
    assert base_ui.llm_task.tool_factories == [surface]
    assert base_ui.llm_task.get_all_tools(MagicMock()) == [_chat_tool]
