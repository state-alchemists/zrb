"""What a hook's tools ask for, and what the main agent's still ask for.

A hook agent runs with nobody at the desk, so the `purpose` phrase it narrates
is heard by no one — and a `Grep` that leaves it out was failing for a sentence
nobody was going to hear. The main agent keeps the requirement.
"""

import inspect
from typing import Any

from zrb.llm.contracts.shared.tool_registry import tool_registry
from zrb.llm.engine.agent.hook_agent import resolve_agent_hook_tools


def _function(tool: Any) -> Any:
    """The callable behind a tool, whether the registry holds one or a `Tool`."""
    return getattr(tool, "function", tool)


def _purpose(tool: Any) -> inspect.Parameter | None:
    return inspect.signature(_function(tool)).parameters.get("purpose")


def test_a_hook_tool_may_leave_the_purpose_out():
    tools = resolve_agent_hook_tools(["Grep"])
    assert tools, "Grep should resolve for a hook"
    purpose = _purpose(tools[0])
    assert purpose is not None, "the hook tool should still offer the phrase"
    assert purpose.default is not inspect.Parameter.empty


def test_the_same_tool_still_requires_the_purpose_for_everyone_else():
    """The relaxation is a copy: the registry's entry is untouched."""
    tools = resolve_agent_hook_tools(["Grep"])
    assert tools
    purpose = _purpose(tool_registry.tools_by_name()["Grep"])
    assert purpose is not None
    assert purpose.default is inspect.Parameter.empty


def test_a_tool_that_already_offers_an_optional_purpose_is_left_alone():
    """`CreateGoal` declares `purpose` itself; the copy must not add a second."""
    tools = resolve_agent_hook_tools(["CreateGoal"])
    assert tools, "CreateGoal should resolve for a hook"
    purpose = _purpose(tools[0])
    assert purpose is not None
    assert purpose.default is not inspect.Parameter.empty
