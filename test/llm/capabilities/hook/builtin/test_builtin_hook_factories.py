"""The built-in hook factories every `HookManager` seeds itself with.

`BUILTIN_HOOK_FACTORIES` is the whole list, in registration order. It is named
in `docs/architecture/0-system/bootstrap.md`; this file is what pins it.
"""

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin import (
    BUILTIN_HOOK_FACTORIES,
    BuiltinHookFactory,
    register_cue_hook,
    register_finish_nudge_hook,
    register_memory_reviewer_hook,
    register_recall_hook,
    register_week_note_hook,
)
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.hook.registry import HookRegistry
from zrb.llm.capabilities.hook.skill_frontmatter import register_skill_frontmatter_hooks

_PREFIX = CFG.ENV_PREFIX

_EXPECTED_HOOK_NAMES = {
    "finish-nudge",
    "memory-cue",
    "memory-cue-guard",
    "memory-event-log",
    "memory-interrupt-log",
    "memory-recall",
    "memory-review-flush",
    "memory-reviewer",
    "memory-week",
}


@pytest.fixture
def every_builtin_on(monkeypatch):
    "Switch on every toggle a built-in factory reads, so each one registers."
    monkeypatch.setenv(f"{_PREFIX}_LLM_MEMORY_ENABLED", "1")
    monkeypatch.setenv(f"{_PREFIX}_LLM_MEMORY_TOOL_GUARD_ENABLED", "1")
    monkeypatch.setenv(f"{_PREFIX}_LLM_MEMORY_REVIEWER_ENABLED", "1")
    monkeypatch.setenv(f"{_PREFIX}_LLM_MEMORY_REVIEWER_BATCH_TURNS", "1")
    monkeypatch.setenv(f"{_PREFIX}_LLM_FINISH_NUDGE_ENABLED", "1")
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOKS", "")


def _registered(manager: HookManager) -> list[tuple[str, str]]:
    "Every (event, hook name) the manager holds, global hooks under `*`."
    registry = manager.registry
    found = [("*", _name(registry, hook)) for hook in registry.get_global_hooks()]
    for event in HookEvent:
        found += [(event.value, _name(registry, h)) for h in registry.get_hooks(event)]
    return sorted(found)


def _name(registry: HookRegistry, hook) -> str:
    config = registry.get_hook_config(hook)
    return config.name if config is not None else repr(hook)


def test_the_builtin_hook_factories_are_these_in_this_order():
    assert [(f.name, f.register) for f in BUILTIN_HOOK_FACTORIES] == [
        ("memory-reviewer", register_memory_reviewer_hook),
        ("memory-recall", register_recall_hook),
        ("memory-cue", register_cue_hook),
        ("memory-week", register_week_note_hook),
        ("finish-nudge", register_finish_nudge_hook),
        ("skill-frontmatter", register_skill_frontmatter_hooks),
    ]


def test_a_fresh_manager_runs_the_tuple_in_order(monkeypatch):
    ran: list[str] = []
    stand_ins = tuple(
        BuiltinHookFactory(name, lambda _manager, name=name: ran.append(name))
        for name in ("first", "second", "third")
    )
    monkeypatch.setattr(
        "zrb.llm.capabilities.hook.manager.manager.BUILTIN_HOOK_FACTORIES", stand_ins
    )

    HookManager(search_dirs=[], registry=HookRegistry()).scan()

    assert ran == ["first", "second", "third"]


def test_a_fresh_manager_registers_the_hooks_the_factories_name(every_builtin_on):
    manager = HookManager(search_dirs=[], registry=HookRegistry())
    manager.scan()
    assert set(manager.registry.get_configs()) == _EXPECTED_HOOK_NAMES


def test_reload_does_not_register_a_builtin_hook_twice(every_builtin_on):
    manager = HookManager(search_dirs=[], registry=HookRegistry())
    manager.scan()
    before = _registered(manager)
    assert before

    manager.reload()
    manager.reload()

    assert _registered(manager) == before
