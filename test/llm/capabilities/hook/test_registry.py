"Tests for the `HookRegistry` split-out (ADR-0090)."

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookResult
from zrb.llm.capabilities.hook.contracts.schema import CommandHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.hook.registry import HookRegistry, hook_registry


@pytest.fixture
def registry():
    return HookRegistry()


@pytest.fixture
def manager(registry):
    return HookManager(registry=registry, search_dirs=[])


def _hook(name="h"):
    async def hook(ctx) -> HookResult:
        return HookResult(success=True, output=name)

    hook.__name__ = name
    return hook


def _config(event: HookEvent, priority: int = 0) -> HookConfig:
    return HookConfig(
        name="cfg",
        events=[event],
        type=HookType.COMMAND,
        config=CommandHookConfig(command=""),
        priority=priority,
    )


def test_registry_constructed_empty(registry):
    assert registry.get_hooks(HookEvent.NOTIFICATION) == []
    assert registry.get_global_hooks() == []


def test_manager_defaults_to_fresh_isolated_registry():
    manager = HookManager()
    assert manager.registry is not hook_registry
    another = HookManager()
    assert another.registry is not manager.registry


def test_singleton_is_hook_registry():
    assert isinstance(hook_registry, HookRegistry)


def test_register_event_hook(manager, registry):
    hook = _hook()
    manager.add_hook(hook, events=[HookEvent.NOTIFICATION])
    assert registry.get_hooks(HookEvent.NOTIFICATION) == [hook]
    assert registry.get_global_hooks() == []


def test_register_global_hook(manager, registry):
    hook = _hook()
    manager.add_hook(hook)
    assert registry.get_global_hooks() == [hook]
    assert registry.get_hooks(HookEvent.NOTIFICATION) == []


def test_register_global_with_empty_events(manager, registry):
    hook = _hook()
    manager.add_hook(hook, events=[])
    assert registry.get_global_hooks() == [hook]


def test_register_hook_multiple_events(manager, registry):
    hook = _hook()
    manager.add_hook(hook, events=[HookEvent.STOP, HookEvent.SESSION_END])
    assert registry.get_hooks(HookEvent.STOP) == [hook]
    assert registry.get_hooks(HookEvent.SESSION_END) == [hook]


def test_a_hook_added_at_index_zero_runs_ahead_of_the_hooks_registered_before_it(
    manager, registry
):
    """Order is the order they run in, and a hook without a config has no priority to say it with.
    Speech's Stop hook is one: it queues a line and returns, and it must not wait behind a
    judge that reads the turn for half a minute (see `register_hooks` in the speech feature).
    """
    judge, speech = _hook("judge"), _hook("speech")
    manager.add_hook(judge, events=[HookEvent.STOP])
    manager.add_hook(speech, events=[HookEvent.STOP], index=0)
    assert registry.get_hooks(HookEvent.STOP) == [speech, judge]
    manager.remove_hook(speech)
    assert registry.get_hooks(HookEvent.STOP) == [
        judge
    ], "removing a hook that was put in front left it behind, or took another with it"


def test_a_global_hook_added_at_index_zero_runs_ahead_of_the_others(manager, registry):
    front, rest = _hook("front"), _hook("rest")
    manager.add_hook(rest)
    manager.add_hook(front, index=0)
    assert registry.get_global_hooks() == [front, rest]


def test_hook_with_config_recorded(manager, registry):
    hook = _hook()
    config = _config(HookEvent.NOTIFICATION, priority=5)
    manager.add_hook(hook, events=[HookEvent.NOTIFICATION], config=config)
    assert registry.get_hook_config(hook) is config


def test_record_config_for_debugging(registry):
    config = _config(HookEvent.NOTIFICATION, priority=5)
    registry.record_config("cfg", config)
    assert registry.get_configs()["cfg"] is config


def test_remove_hook_drops_everywhere(manager, registry):
    hook = _hook()
    manager.add_hook(hook, events=[HookEvent.STOP, HookEvent.SESSION_END])
    manager.remove_hook(hook)
    assert registry.get_hooks(HookEvent.STOP) == []
    assert registry.get_hooks(HookEvent.SESSION_END) == []
    assert registry.get_hook_config(hook) is None


def test_remove_global_hook(manager, registry):
    hook = _hook()
    manager.add_hook(hook)
    manager.remove_hook(hook)
    assert registry.get_global_hooks() == []


def test_remove_event_hooks_keeps_global(manager, registry):
    event_hook = _hook("event")
    global_hook = _hook("global")
    manager.add_hook(event_hook, events=[HookEvent.NOTIFICATION])
    manager.add_hook(global_hook)
    manager.remove_event_hooks(HookEvent.NOTIFICATION)
    assert registry.get_hooks(HookEvent.NOTIFICATION) == []
    assert registry.get_global_hooks() == [global_hook]


def test_remove_hook_unknown_is_noop(manager):
    manager.remove_hook(_hook())


def test_set_hooks_replaces_event(manager, registry):
    old = _hook("old")
    new_hook = _hook("new")
    manager.add_hook(old, events=[HookEvent.NOTIFICATION])
    manager.set_hooks(HookEvent.NOTIFICATION, [new_hook])
    assert registry.get_hooks(HookEvent.NOTIFICATION) == [new_hook]
    assert old not in registry.get_hooks(HookEvent.NOTIFICATION)


def test_set_hooks_with_configs(manager, registry):
    new_hook = _hook("new")
    config = _config(HookEvent.NOTIFICATION, priority=9)
    manager.set_hooks(HookEvent.NOTIFICATION, [new_hook], configs={new_hook: config})
    assert registry.get_hook_config(new_hook) is config


def test_set_hooks_prunes_stale_configs(manager, registry):
    old = _hook("old")
    new_hook = _hook("new")
    config = _config(HookEvent.NOTIFICATION)
    manager.add_hook(old, events=[HookEvent.NOTIFICATION], config=config)
    manager.set_hooks(HookEvent.NOTIFICATION, [new_hook])
    assert registry.get_hook_config(old) is None


def test_remove_event_hooks_prunes_stale_configs(manager, registry):
    hook = _hook("h")
    config = _config(HookEvent.NOTIFICATION)
    manager.add_hook(hook, events=[HookEvent.NOTIFICATION], config=config)
    manager.remove_event_hooks(HookEvent.NOTIFICATION)
    assert registry.get_hook_config(hook) is None


def test_reload_clears_registered_hooks(manager, registry):
    hook = _hook()
    manager.add_hook(hook, events=[HookEvent.NOTIFICATION])
    manager.reload()

    assert registry.get_hooks(HookEvent.NOTIFICATION) == []


def test_llm_hooks_allowlist_filters_event_and_global(registry, monkeypatch):
    event = HookEvent.SESSION_START
    alpha, beta = _hook("alpha"), _hook("beta")
    registry.add_hook(alpha, events=[event])
    registry.add_hook(beta, events=[event])
    gamma = _hook("gamma")
    registry.add_hook(gamma)
    monkeypatch.setenv("ZRB_LLM_HOOKS", "beta,gamma")
    assert registry.get_hooks(event) == [beta]
    assert registry.get_global_hooks() == [gamma]
    monkeypatch.setenv("ZRB_LLM_HOOKS", "")
    assert set(registry.get_hooks(event)) == {alpha, beta}
    assert registry.get_global_hooks() == [gamma]


def test_llm_hooks_allowlist_uses_config_name(registry, monkeypatch):
    event = HookEvent.PRE_COMPACT

    async def hook(ctx) -> HookResult:
        return HookResult(success=True, output="x")

    config = _config(event)
    registry.add_hook(hook, events=[event], config=config)
    monkeypatch.setenv("ZRB_LLM_HOOKS", "cfg")
    assert registry.get_hooks(event) == [hook]
    monkeypatch.setenv("ZRB_LLM_HOOKS", "not-cfg")
    assert registry.get_hooks(event) == []
