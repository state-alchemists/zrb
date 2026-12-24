"""Registering a built-in hook that runs a plain callable instead of an agent."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.capabilities.hook.contracts.interface import HookCallable
    from zrb.llm.capabilities.hook.contracts.schema import HookConfig
    from zrb.llm.capabilities.hook.manager import HookManager


def register_callable_hook(
    manager: "HookManager",
    config: "HookConfig",
    create_hook: "Callable[[], HookCallable]",
) -> None:
    """Register *config* with the callable *create_hook* builds, once per manager.

    The name check is what makes "once" true: `register_hook_config` does not
    refuse a duplicate — it returns `None` only for a disabled config — so a
    second scan would append a second copy. A fresh manager never repeats the
    factory, but `search_dirs` can be reassigned on a live one, which clears
    `_loaded` and re-scans without clearing the registry.

    The callable is swapped in afterwards because such a hook names an
    `AgentHookConfig` for the manager's sake and must never build an agent.
    """
    if config.name in manager.registry.get_configs():
        return
    registered = manager.register_hook_config(config, source="builtin")
    if registered is None:
        return
    manager.remove_hook(registered)
    manager.add_hook(create_hook(), config.events, config)
