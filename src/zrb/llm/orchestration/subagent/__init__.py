"""The sub-agent roster — `SubAgentManager` and the instance every caller shares —
and the `SubAgentRegistry` of definitions registered in code."""

from zrb.llm.orchestration.subagent.manager import (
    SubAgentDefinition,
    SubAgentManager,
    sub_agent_manager,
)
from zrb.llm.orchestration.subagent.registry import SubAgentRegistry, sub_agent_registry

__all__ = [
    "SubAgentManager",
    "SubAgentDefinition",
    "sub_agent_manager",
    "SubAgentRegistry",
    "sub_agent_registry",
]
