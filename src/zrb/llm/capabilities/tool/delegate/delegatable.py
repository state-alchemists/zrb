"""Which sub-agents the caller's permission policy lets it delegate to."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.contracts.shared.delegation_api import SubAgentManagerAPI


def get_delegatable_agents(sub_agent_manager: SubAgentManagerAPI) -> list:
    """Agents the current permission policy permits delegating to."""
    # lazy: tests patch zrb.llm.capabilities.permission.get_effective_policy; hoisting bypasses the mock
    from zrb.llm.capabilities.permission import DENY, Capability, get_effective_policy

    agents = sub_agent_manager.scan()
    policy = get_effective_policy()
    if policy is None:
        return agents
    return [
        a
        for a in agents
        if policy.decide("DelegateToAgent", Capability.DELEGATE, {"agent_name": a.name})
        != DENY
    ]
