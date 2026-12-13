"""The roster of sub-agents: discovery, registration, agent construction.

`SubAgentManager` is one object assembled from parts that each own one job:
`discovery` scans the agent directories on first use and again on demand,
`roster` holds the registrations and resolves one by name, `tools` keeps the
tool surface a built agent gets, and `loading`/`search` are the two halves
discovery drives — parsing a definition file, and ordering the directories.
`SubAgentManager` itself keeps construction and the building surface, and
`sub_agent_manager` is the instance every caller shares.
"""

from zrb.llm.orchestration.subagent.manager.discovery import SubAgentManagerDiscovery
from zrb.llm.orchestration.subagent.manager.manager import (
    SubAgentDefinition,
    SubAgentManager,
    sub_agent_manager,
)
from zrb.llm.orchestration.subagent.manager.roster import SubAgentManagerRoster
from zrb.llm.orchestration.subagent.manager.tools import SubAgentManagerTools

__all__ = [
    "SubAgentDefinition",
    "SubAgentManager",
    "SubAgentManagerDiscovery",
    "SubAgentManagerRoster",
    "SubAgentManagerTools",
    "sub_agent_manager",
]
