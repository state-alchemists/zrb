"""The `/usage` Tools section: which tools were called, and which never were."""

from __future__ import annotations

from collections.abc import Iterable

from zrb.llm.contracts.shared.tool_registry import tool_name, tool_registry
from zrb.llm.contracts.shared.usage_log import UsageRecord

_TOP_TOOLS = 8
_NEVER_CALLED_SHOWN = 12

# The names one tool has been counted under, where the name is not the tool's
# own. A delegated lane spells a read `read_file`; the log keeps what the model
# sent, and the count answers "which tools did the work", so the two spellings
# are one row. Only a name that really is the same tool belongs here: `BoardRead`
# was replaced by `BoardMap`, which is a second tool rather than an alias, and a
# malformed call is not a tool at all.
_FORMER_NAMES = {"read_file": "Read"}


def get_registered_tool_names() -> list[str]:
    """The names of the tools registered on this machine right now.

    Tools a factory produces per run (MCP, LSP, worktree) are not here, so the
    never-called list is relative to this fixed set."""
    return sorted({name for name in map(tool_name, tool_registry.get_tools()) if name})


def render_tools_section(
    records: list[UsageRecord], registered: list[str]
) -> list[str]:
    """The lines of the Tools section; empty when no run counted a tool."""
    counted = _sum_counts(record.tool_counts for record in records)
    if not counted:
        return []
    spelling = _spelling_map(
        [counted, *(record.tool_errors for record in records)], registered
    )
    calls = _sum_counts((record.tool_counts for record in records), spelling)
    errors = _sum_counts((record.tool_errors for record in records), spelling)
    ranked = sorted(calls.items(), key=lambda item: (-item[1], item[0]))
    lines = ["  Tools"]
    for name, count in ranked[:_TOP_TOOLS]:
        failed = errors.get(name, 0)
        detail = f"{failed} error(s)" if failed else ""
        lines.append(f"    {name:<28}{count:>6} call(s)  {detail}".rstrip())
    if len(ranked) > _TOP_TOOLS:
        lines.append(f"    +{len(ranked) - _TOP_TOOLS} more tool(s) called")
    lines.extend(_never_called(calls, registered))
    return lines


def _never_called(calls: dict[str, int], registered: list[str]) -> list[str]:
    idle = sorted(name for name in registered if name not in calls)
    if not idle:
        return []
    shown = ", ".join(idle[:_NEVER_CALLED_SHOWN])
    more = len(idle) - _NEVER_CALLED_SHOWN
    suffix = f", +{more} more" if more > 0 else ""
    return [
        f"    never called ({len(idle)} of {len(registered)} registered on this "
        f"machine): {shown}{suffix}"
    ]


def _spelling_map(
    maps: Iterable[dict[str, int]], registered: list[str]
) -> dict[str, str]:
    """Every counted name mapped to the name it is counted under.

    A name registered on this machine matches its own spelling whatever case it
    was sent in, and a former name maps to the tool that replaced it. Every
    other name — a lane's own tool, a malformed call — keeps its row: dropping
    it would make the count wrong in the other direction."""
    by_lower = {name.lower(): name for name in registered}
    spelling: dict[str, str] = {}
    for counts in maps:
        for name in counts:
            if name in spelling:
                continue
            spelling[name] = _FORMER_NAMES.get(name) or by_lower.get(name.lower(), name)
    return spelling


def _sum_counts(
    maps: Iterable[dict[str, int]], spelling: dict[str, str] | None = None
) -> dict[str, int]:
    total: dict[str, int] = {}
    for counts in maps:
        for name, count in counts.items():
            key = spelling.get(name, name) if spelling else name
            total[key] = total.get(key, 0) + count
    return total
