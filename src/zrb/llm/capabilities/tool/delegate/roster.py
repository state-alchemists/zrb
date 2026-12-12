"""Sub-agent roster formatting, lookup errors, and the SearchAgent tool."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.delegation_api import default_sub_agent_manager
from zrb.llm.contracts.util.roster import cap_items, search_roster
from zrb.util.string.suggestion import suggest_name

if TYPE_CHECKING:
    from zrb.llm.contracts.shared.delegation_api import SubAgentManagerAPI


def create_search_agent_tool(
    sub_agent_manager: SubAgentManagerAPI | None = None,
):
    if sub_agent_manager is None:
        sub_agent_manager = default_sub_agent_manager()

    @requires_purpose
    async def search_agent(
        query: Annotated[
            str,
            Field(
                description=(
                    "Free-text match against agent name/description. Empty "
                    "returns every agent."
                )
            ),
        ] = "",
        purpose: Purpose = "",
    ) -> str:
        agents = _sort_agents(_get_delegatable_agents(sub_agent_manager))
        return search_roster(agents, query) or _format_no_agent_match_message(query)

    setattr(search_agent, "zrb_is_delegate_tool", True)
    search_agent.__name__ = "SearchAgent"
    search_agent.__doc__ = (
        "Searches the sub-agent roster by name or description.\n\n"
        "Use it when the AVAILABLE AGENTS roster in a delegation tool is "
        "truncated, or you need an agent not listed there.\n\n"
        "query: words to match against agent names and descriptions "
        "(case-insensitive). Leave empty to list delegatable agents unfiltered; "
        "the listing caps at 30 matches — narrow the query for the rest."
    )
    tag(search_agent, Capability.DELEGATE)
    return search_agent


def agent_roster_doc(sub_agent_manager: SubAgentManagerAPI) -> str:
    """The `AVAILABLE AGENTS` block for a delegation tool's docstring.

    Capped by ``LLM_MAX_AGENTS_IN_ROSTER``; the overflow points to ``SearchAgent``.
    """
    agents = _get_delegatable_agents(sub_agent_manager)
    if not agents:
        return "- No sub-agents found."
    agents = _sort_agents(agents)
    shown, hidden = cap_items(agents, CFG.LLM_MAX_AGENTS_IN_ROSTER)
    lines = "\n".join(f"- `{a.name}`: {a.description}" for a in shown)
    if hidden > 0:
        lines += f"\n(+{hidden} more — use SearchAgent to find them)"
    return lines


def agent_not_found_message(
    agent_name: str, sub_agent_manager: SubAgentManagerAPI
) -> str:
    """Error text for an unknown `agent_name`, with the closest match and the valid names."""
    names = [a.name for a in _sort_agents(_get_delegatable_agents(sub_agent_manager))]
    if not names:
        return (
            f"Sub-agent '{agent_name}' not found: no sub-agents are registered. "
            "[SYSTEM SUGGESTION]: Do the work yourself — delegation is "
            "unavailable in this session."
        )
    close = suggest_name(agent_name, names, limit=1)
    suggestion = f" Did you mean '{close[0]}'?" if close else ""
    shown, hidden = cap_items(names, CFG.LLM_MAX_AGENTS_IN_ROSTER)
    more = f", and {hidden} more (use SearchAgent to list them)" if hidden > 0 else ""
    return (
        f"Sub-agent '{agent_name}' not found.{suggestion} "
        f"[SYSTEM SUGGESTION]: Available agents are: {', '.join(shown)}{more}. "
        "Call again with one of these exact names, or do the work yourself."
    )


def _get_delegatable_agents(sub_agent_manager: SubAgentManagerAPI) -> list:
    """Agents the current permission policy permits delegating to."""
    # lazy: tests patch zrb.llm.capabilities.permission.get_effective_policy; hoisting bypasses the mock
    from zrb.llm.capabilities.permission import DENY, get_effective_policy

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


def _sort_agents(agents: list) -> list:
    """Put built-in core agents first, then sort each group by name."""
    return sorted(
        agents,
        key=lambda agent: (
            0 if "core_agents" in Path(agent.path).parts else 1,
            agent.name,
        ),
    )


def _format_no_agent_match_message(query: str) -> str:
    """Text for an empty search result, naming the way back."""
    if query.strip():
        return (
            f"No agents match '{query.strip()}'. [SYSTEM SUGGESTION]: retry with "
            "broader terms — matching covers agent names and descriptions."
        )
    return "No delegatable agents are registered."
