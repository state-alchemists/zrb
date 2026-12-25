"""Tests for agent runtime-state wrappers (zrb.llm.contracts.shared.agent_state)."""

from __future__ import annotations

import asyncio

import pytest

from zrb.llm.contracts.shared.agent_state import (
    get_current_agent_run_scope,
    get_current_approval_channel,
    get_current_tool_confirmation,
    get_current_turn_id,
    get_current_ui,
    get_current_yolo,
    is_current_run_nested,
    override_run_scope,
)


def test_default_values_are_safe():
    # With no scope bound every getter answers its field's default.
    assert get_current_ui() is None
    assert get_current_yolo() is False
    assert get_current_tool_confirmation() is None
    assert get_current_approval_channel() is None
    assert get_current_agent_run_scope() == ""
    assert get_current_turn_id() == ""
    assert is_current_run_nested() is False


def test_agent_run_scope_getter_reads_the_scope():
    with override_run_scope(run_id="my-session"):
        assert get_current_agent_run_scope() == "my-session"
    assert get_current_agent_run_scope() == ""


def test_ui_getter_reads_the_scope():
    sentinel_ui = object()
    with override_run_scope(ui=sentinel_ui):
        assert get_current_ui() is sentinel_ui
    assert get_current_ui() is None


def test_yolo_getter_reads_the_scope():
    with override_run_scope(yolo=True):
        assert get_current_yolo() is True
    assert get_current_yolo() is False


def test_tool_confirmation_getter_reads_the_scope():
    def fake_confirmation(_call):
        return None

    with override_run_scope(tool_confirmation=fake_confirmation):
        assert get_current_tool_confirmation() is fake_confirmation
    assert get_current_tool_confirmation() is None


def test_approval_channel_getter_reads_the_scope():
    sentinel_channel = object()
    with override_run_scope(approval_channel=sentinel_channel):
        assert get_current_approval_channel() is sentinel_channel
    assert get_current_approval_channel() is None


def test_getters_are_isolated_per_task():
    """Each asyncio task gets its own copy of the scope binding."""
    sentinel_a = object()
    sentinel_b = object()
    captured: dict[str, object | None] = {}

    async def task_a():
        with override_run_scope(ui=sentinel_a):
            await asyncio.sleep(0.01)
            captured["a"] = get_current_ui()

    async def task_b():
        with override_run_scope(ui=sentinel_b):
            await asyncio.sleep(0.01)
            captured["b"] = get_current_ui()

    async def runner():
        await asyncio.gather(task_a(), task_b())

    asyncio.run(runner())
    assert captured["a"] is sentinel_a
    assert captured["b"] is sentinel_b


@pytest.mark.parametrize(
    "getter, field, value",
    [
        (get_current_ui, "ui", "ui-marker"),
        (get_current_yolo, "yolo", True),
        (get_current_tool_confirmation, "tool_confirmation", lambda c: None),
        (get_current_approval_channel, "approval_channel", "chan-marker"),
        (get_current_turn_id, "turn_id", "turn-marker"),
    ],
)
def test_getter_answers_what_the_scope_holds(getter, field, value):
    with override_run_scope(**{field: value}):
        assert getter() == value


def test_every_context_var_and_its_getter_is_exported():
    """`from zrb.llm.contracts.shared.agent_state import *` must see what `zrb.contextvars`
    indexes; a new ContextVar left out of `__all__` silently goes missing."""
    from contextvars import ContextVar

    from zrb.llm.contracts.shared import agent_state

    names = {
        name
        for name, value in vars(agent_state).items()
        if isinstance(value, ContextVar) and not name.startswith("_")
    }
    getters = {f"get_{name}" for name in names if hasattr(agent_state, f"get_{name}")}
    assert names | getters <= set(agent_state.__all__)
