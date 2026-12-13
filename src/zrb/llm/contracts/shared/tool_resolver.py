"""Resolve tool names without importing the tool package."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

# The names a tool answers to besides its own. Claude spells zrb's ``Shell`` as
# ``Bash``, and the PascalCase rename left each tool's older snake_case name
# behind as its Python symbol, so `read_file` still means `Read` to anyone who
# learned the tool by the name it had before.
_TOOL_NAME_ALIASES = {"bash": "Shell", "read_file": "Read"}


def canonical_tool_name(name: str) -> str:
    """The zrb tool name that *name* refers to — a Claude-compatible alias, or a
    name the tool carried before the PascalCase rename."""
    return _TOOL_NAME_ALIASES.get(name.lower(), name)


def resolved_tool_name(tool: Any) -> str | None:
    """The registered name of *tool* — its `Tool.name`, or a plain function's
    `__name__`."""
    raw = getattr(tool, "name", None)
    if raw is not None:
        return raw
    return getattr(tool, "__name__", None)


def resolve_tools_by_name(
    names: Sequence[str],
    registry: "dict[str, Any]",
    factories: Sequence[Callable[[Any], Any]] = (),
    ctx: Any = None,
) -> list[Any]:
    """Resolve *names* against *registry* first, then against tools produced
    by *factories* (evaluated against *ctx*) for any name the registry
    doesn't cover.

    The registry alone serves `SubAgentManager`'s named `tools:` list — it only
    holds statically-registered tools (`agent/tool_seed.py`'s
    `seed_default_tools`). Config-gated tools such as the memory ones are
    registered as factories instead and are invisible to a registry-only lookup;
    passing *factories* lets a caller (a hook, for example) name those too.
    Delegate tools are always excluded. A name that matches nothing resolves to
    nothing, silently.
    """
    resolved: list[Any] = []
    remaining: list[str] = []
    for name in names:
        canon = canonical_tool_name(name)
        tool = registry.get(canon)
        if tool is not None:
            if not getattr(tool, "zrb_is_delegate_tool", False):
                resolved.append(tool)
        else:
            remaining.append(canon)

    if not remaining or not factories:
        return resolved

    wanted = set(remaining)
    for factory in factories:
        produced = factory(ctx)
        produced_list = produced if isinstance(produced, list) else [produced]
        for tool in produced_list:
            if resolved_tool_name(tool) in wanted and not getattr(
                tool, "zrb_is_delegate_tool", False
            ):
                resolved.append(tool)
    return resolved
