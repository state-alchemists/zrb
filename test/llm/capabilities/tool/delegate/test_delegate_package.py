"""The delegate package re-exports every public tool, runner and helper."""

from unittest.mock import MagicMock

import zrb.llm.capabilities.tool.delegate as delegate
from zrb.llm.capabilities.permission import Capability, tool_capability
from zrb.llm.capabilities.tool.delegate.history import persist_subagent_history
from zrb.llm.capabilities.tool.delegate.roster import (
    agent_not_found_message,
    agent_roster_doc,
    create_search_agent_tool,
)
from zrb.llm.capabilities.tool.delegate.runner import (
    AgentTaskResult,
    fire_subagent_hook,
    run_agent_task,
)
from zrb.llm.capabilities.tool.delegate.tool import create_delegate_to_agent_tool
from zrb.llm.presentation.ui.buffered.ui import BufferedUI


def test_the_package_reexports_the_public_names():
    assert delegate.AgentTaskResult is AgentTaskResult
    assert delegate.BufferedUI is BufferedUI
    assert delegate.agent_not_found_message is agent_not_found_message
    assert delegate.agent_roster_doc is agent_roster_doc
    assert delegate.create_delegate_to_agent_tool is create_delegate_to_agent_tool
    assert delegate.create_search_agent_tool is create_search_agent_tool
    assert delegate.fire_subagent_hook is fire_subagent_hook
    assert delegate.persist_subagent_history is persist_subagent_history
    assert delegate.run_agent_task is run_agent_task


def test_the_tools_keep_the_capability_they_are_tagged_with():
    manager = MagicMock()
    manager.scan.return_value = []
    delegate_tool = delegate.create_delegate_to_agent_tool(manager)
    search_tool = delegate.create_search_agent_tool(manager)
    assert delegate_tool.__name__ == "DelegateToAgent"
    assert search_tool.__name__ == "SearchAgent"
    assert tool_capability(delegate_tool) is Capability.DELEGATE
    assert tool_capability(search_tool) is Capability.DELEGATE
