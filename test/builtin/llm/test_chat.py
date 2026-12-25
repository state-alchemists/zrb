"""Delegate tool registration on the built-in chat task follows the profile.

``minimal`` is the one profile that drops delegation (ADR-0050): the roster
schema and fan-out machinery never reach a ~3B model. Drive the public tool
factory against the environment and assert on what it produces.
"""

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from zrb.builtin.llm.chat import llm_chat
from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.tool.delegate import (
    AgentTaskResult,
    create_delegate_to_agent_tool,
)
from zrb.llm.capabilities.tool.delegate.background import get_background_registry
from zrb.llm.contracts.shared.tool_registry import tool_name


def _names(profile: str, model: str | None = None) -> list[str]:
    with patch.dict("os.environ", {"ZRB_LLM_PROFILE": profile}):
        context = Context(SharedContext(input={"model": model or ""}), "test", 0, "")
        delegate_names = {
            "DelegateToAgent",
            "SearchAgent",
            "GetDelegationResult",
        }
        return [
            name
            for tool in llm_chat.get_all_tools(context)
            if (name := tool_name(tool)) in delegate_names
        ]


def test_standard_profile_registers_the_delegate_tools():
    assert set(_names("standard")) == {
        "DelegateToAgent",
        "SearchAgent",
        "GetDelegationResult",
    }


def test_capable_profile_registers_the_delegate_tools():
    assert set(_names("capable")) == {
        "DelegateToAgent",
        "SearchAgent",
        "GetDelegationResult",
    }


def _tools_by_name(profile: str = "standard") -> dict:
    with patch.dict("os.environ", {"ZRB_LLM_PROFILE": profile}):
        context = Context(SharedContext(input={"model": ""}), "test", 0, "")
        return {tool_name(tool): tool for tool in llm_chat.get_all_tools(context)}


def test_delegation_follow_up_tools_are_not_deferred():
    """A search to reveal a tool rewrites the tools block and drops the
    provider's prefix cache for the whole history, so the follow-ups of
    ``DelegateToAgent`` load with it."""
    tools = _tools_by_name()
    for name in (
        "DelegateToAgent",
        "SearchAgent",
        "GetDelegationResult",
        "SendMessageToSubagent",
    ):
        assert tools[name].defer_loading is False, name


def test_session_message_tools_are_not_deferred_when_enabled():
    with patch.dict("os.environ", {"ZRB_LLM_SESSION_MESSAGE_ENABLED": "1"}):
        tools = _tools_by_name()
    for name in ("ListSessions", "SendMessageToSession"):
        assert tools[name].defer_loading is False, name


def test_session_message_tools_are_absent_when_disabled():
    with patch.dict("os.environ", {"ZRB_LLM_SESSION_MESSAGE_ENABLED": "0"}):
        tools = _tools_by_name()
    assert "ListSessions" not in tools
    assert "SendMessageToSession" not in tools


def test_minimal_profile_registers_no_delegate_tools():
    assert _names("minimal") == []


def test_auto_profile_uses_the_run_model_for_delegate_registration():
    assert _names("auto", "ollama:qwen2.5:3b") == []


@pytest.mark.asyncio
async def test_background_delegation_notice_reaches_the_chat_live_context():
    """The parent must learn a finished background delegation on its own next
    turn, instead of relying on the model remembering to poll
    GetDelegationResult — driven end-to-end through the same
    ``prompt_manager`` the built-in chat task composes its prompt from."""

    async def quick_task(*args, **kwargs):
        return AgentTaskResult("agent", "ok", None)

    delegate = create_delegate_to_agent_tool(MagicMock())
    try:
        with (
            patch(
                "zrb.llm.capabilities.tool.delegate.runner.run_agent_task",
                side_effect=quick_task,
            ),
            patch(
                "zrb.llm.capabilities.tool.delegate.background.get_current_ui",
                return_value=MagicMock(),
            ),
        ):
            msg = await delegate("agent", "deliver", "do it", [], background=True)
            for _ in range(5):
                await asyncio.sleep(0)

        handle = msg.split("Handle:")[1].split(".")[0].strip()
        live_context = llm_chat.prompt_manager.create_live_context(
            Context(SharedContext(), "test", 0, "")
        )
        assert handle in live_context
        assert "GetDelegationResult" in live_context
    finally:
        get_background_registry().cancel_all()


def test_each_argument_formatter_is_registered_once():
    formatters = llm_chat.argument_formatters
    assert len(formatters) == len(set(formatters))
