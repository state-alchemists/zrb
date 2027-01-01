"""The approval-skip decision every run route shares.

A hard ask never skips approval, the permission policy decides next, and the
route's fallback answers only when neither did. The order is the same on every
route; only the fallback differs — a chat task reads its live xcom, a sub-agent
reads the ambient yolo state.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from zrb.llm.capabilities.permission import (
    ALLOW,
    ASK,
    DENY,
    Capability,
    get_effective_policy,
)
from zrb.llm.engine.agent.run.hard_asks import get_llm_tool_name, is_hard_ask_call
from zrb.util.signature import can_take_positional

CapabilityResolver = Callable[[str], Capability]


def get_policy_skip_decision(
    tool_def: object,
    cap_by_name: Mapping[str, Capability] | None = None,
    args: dict | None = None,
    capability_of: CapabilityResolver | None = None,
) -> bool | None:
    """Whether the effective permission policy skips approval for *tool_def*.

    ALLOW and DENY skip it (the gate blocks a DENY at execution); an explicit
    ASK is a hard ask. ``None`` means no policy or no matching rule, leaving
    the decision to the route's fallback.

    *capability_of* reads a tool's capability by name; without it, *cap_by_name*
    supplies the map. *args* is the call's arguments, which an ``arg_pattern``
    rule needs to match.
    """
    policy = get_effective_policy()
    if policy is None:
        return None
    tool_name = getattr(tool_def, "name", str(tool_def)) if tool_def is not None else ""
    capability = (
        capability_of(tool_name)
        if capability_of is not None
        else (cap_by_name or {}).get(tool_name, Capability.UNKNOWN)
    )
    result = policy.decide(tool_name, capability, args or {})
    if result in (ALLOW, DENY):
        return True
    if result == ASK:
        return False
    return None


def create_skip_approval_decision(
    cap_by_name: Mapping[str, Capability] | None,
    fallback: Callable[..., bool],
    capability_of: CapabilityResolver | None = None,
) -> Callable[..., bool]:
    """Build the predicate deciding whether a tool call skips approval.

    A hard ask never skips approval (ADR-0149, ADR-0162, ADR-0150). The policy decides
    next, and *fallback* answers only when neither did; it receives the
    arguments only when its signature accepts them. A route without a name →
    capability map passes *capability_of* instead.
    """
    call_fallback: Callable[..., bool] = (
        fallback
        if can_take_positional(fallback, 2, if_unknown=False)
        else lambda tool_def, args=None: fallback(tool_def)
    )

    def should_skip_approval(tool_def: object = None, args: dict | None = None) -> bool:
        if is_hard_ask_call(get_llm_tool_name(tool_def), args):
            return False
        decision = get_policy_skip_decision(tool_def, cap_by_name, args, capability_of)
        if decision is not None:
            return decision
        return call_fallback(tool_def, args)

    return should_skip_approval
