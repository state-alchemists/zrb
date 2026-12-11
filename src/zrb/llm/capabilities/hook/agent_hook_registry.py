"""Registration seam for the `HookType.AGENT` hook builder.

`zrb.llm.engine.agent` depends on `hook.manager`, so the manager cannot import the
agent subsystem back; `zrb.llm.engine.agent` registers the real builder here
(`agent/hook_agent.py`) instead. Keep this module dependency-free.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Callable, cast

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.contracts.interface import HookCallable
    from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig

# The builder takes the config and the name the hook is registered under, so the
# usage line it files can say which hook spent the tokens.
AgentHookBuilder = Callable[["AgentHookConfig", str], "HookCallable"]
# The shape the seam had before the name was passed. Still accepted: a
# registration made outside zrb is not something this module can rewrite.
LegacyAgentHookBuilder = Callable[["AgentHookConfig"], "HookCallable"]

_builder: "AgentHookBuilder | None" = None


def register_agent_hook_builder(
    builder: "AgentHookBuilder | LegacyAgentHookBuilder",
) -> None:
    """Install the real `HookType.AGENT` builder. Called once, by `zrb.llm.engine.agent`.

    A builder written to take the config alone is installed as it was and called
    that way: the name it cannot see is the one thing it loses, and a hook that
    runs unnamed is a worse seam than one that does not run at all.
    """
    global _builder
    _builder = _with_name(builder)


def get_agent_hook_builder() -> "AgentHookBuilder | None":
    """The registered builder, or `None` if `zrb.llm.engine.agent` was never used."""
    return _builder


def _with_name(
    builder: "AgentHookBuilder | LegacyAgentHookBuilder",
) -> "AgentHookBuilder":
    """*builder* as one that takes the name, whichever shape it was written in."""
    if _is_two_argument_builder(builder):
        return cast("AgentHookBuilder", builder)
    legacy = cast("LegacyAgentHookBuilder", builder)
    return lambda config, name: legacy(config)


def _is_two_argument_builder(
    builder: "AgentHookBuilder | LegacyAgentHookBuilder",
) -> bool:
    """Whether *builder* takes the hook's name, read from its own signature."""
    try:
        parameters = list(inspect.signature(builder).parameters.values())
    except (TypeError, ValueError):
        # A callable whose signature cannot be read is assumed to be the current
        # shape: the manager's call is the one that must keep working.
        return True
    positional = [
        parameter
        for parameter in parameters
        if parameter.kind
        in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
    ]
    accepts_extra = any(
        parameter.kind is parameter.VAR_POSITIONAL for parameter in parameters
    )
    return accepts_extra or len(positional) > 1
