"""`RunScope` is the one typed carrier of a run's state, and every old getter agrees with it.

`current_run_scope` is the only carrier (ADR-0004), so every getter must agree
with the scope in a top-level run, a nested run, an `AuthoritySnapshot` rebind,
a narrowed hook scope and a scope bound outside any run.
"""

from __future__ import annotations

import contextvars
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.execution.executor import (
    ThreadPoolHookExecutor,
    _copy_context_for_hook,
)
from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
from zrb.llm.contracts.shared import agent_state as state
from zrb.llm.contracts.shared.agent_state import (
    UNBOUND_PARENT_RUN,
    RunScope,
    get_current_run_scope,
    override_run_scope,
)
from zrb.llm.contracts.shared.subagent_turn import _bind_captured_approval
from zrb.llm.engine.agent.run.authority_snapshot import (
    AuthoritySnapshot,
    capture_current_authority,
)
from zrb.llm.engine.agent.run.environment import RunEnvironment
from zrb.llm.engine.agent.run.runner import _bind_run_context


def _env(label: str, nested: bool = False) -> RunEnvironment:
    session = SimpleNamespace(
        small_model=f"{label}-small", multimodal_model=f"{label}-multimodal"
    )
    return RunEnvironment(
        ui=SimpleNamespace(session=session),  # type: ignore[arg-type]
        tool_confirmation=lambda call: None,
        yolo=True,
        approval_channel=f"{label}-channel",  # type: ignore[arg-type]
        hook_manager=f"{label}-hooks",  # type: ignore[arg-type]
        permission_policy=None,
        sandbox_policy=None,
        nested=nested,
    )


def _bind(stack: ExitStack, label: str, nested: bool = False, run_scope: str = ""):
    agent = SimpleNamespace(model=f"{label}-model")
    _bind_run_context(
        stack, agent, f"{label}-limiter", _env(label, nested), run_scope  # type: ignore[arg-type]
    )
    scope = get_current_run_scope()
    assert scope is not None
    return scope


# (getter, field on the scope)
_READERS = [
    (state.get_current_ui, "ui"),
    (state.get_current_tool_confirmation, "tool_confirmation"),
    (state.get_current_yolo, "yolo"),
    (state.get_current_approval_channel, "approval_channel"),
    (state.get_current_hook_manager, "hook_manager"),
    (state.get_current_llm_limiter, "limiter"),
    (state.get_current_model, "model"),
    (state.get_current_small_model, "small_model"),
    (state.get_current_multimodal_model, "multimodal_model"),
    (state.get_current_agent_run_scope, "run_id"),
    (state.is_current_run_nested, "is_nested"),
    (state.get_current_turn_id, "turn_id"),
]


def _assert_agree(scope: RunScope) -> None:
    for getter, field in _READERS:
        assert getter() == getattr(scope, field), field


def test_top_level_run_agrees_with_every_getter():
    with ExitStack() as stack:
        scope = _bind(stack, "top", run_scope="session-a")
        _assert_agree(scope)
        assert scope.run_id == "session-a"
        assert scope.parent is None
        assert scope.turn_id != ""
    assert get_current_run_scope() is None
    assert state.get_current_agent_run_scope() == ""


def test_nested_run_chains_to_the_enclosing_scope():
    with ExitStack() as outer:
        top = _bind(outer, "top", run_scope="session-a")
        with ExitStack() as inner:
            child = _bind(inner, "child", nested=True)
            _assert_agree(child)
            assert child.parent is top
            assert child.run_id != top.run_id
            assert state.is_current_run_nested() is True
            with ExitStack() as innermost:
                grandchild = _bind(innermost, "grand", nested=True)
                assert grandchild.parent is child
                assert grandchild.parent.parent is top
        assert get_current_run_scope() is top
        _assert_agree(top)


@pytest.mark.parametrize("nested_in_run", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_nested_is_whether_there_is_a_parent(nested, nested_in_run):
    with ExitStack() as stack:
        enclosing = _bind(stack, "top") if nested_in_run else None
        scope = _bind(stack, "run", nested=nested)
        assert scope.is_nested == (scope.parent is not None)
        assert state.is_current_run_nested() == scope.is_nested == nested
        if not nested:
            # Marked top-level: no parent, even inside another run.
            assert scope.parent is None
        else:
            # Chains to the run it started in; a stand-in when none is bound.
            assert scope.parent is (enclosing or UNBOUND_PARENT_RUN)


def test_authority_snapshot_rebind_agrees_after_the_run_ended():
    with ExitStack() as stack:
        _bind(stack, "delegator", run_scope="session-a")
        authority = capture_current_authority()
    assert get_current_run_scope() is None

    with _bind_captured_approval(authority):
        # No run is bound: a scope holding only what was captured speaks.
        captured = get_current_run_scope()
        assert captured is not None and captured.run_id == ""
        assert state.get_current_tool_confirmation() is authority.tool_confirmation
        assert state.get_current_approval_channel() == "delegator-channel"
        with ExitStack() as stack:
            # The continuation is nested though its parent run has ended.
            resumed = _bind(stack, "resumed", nested=True)
            _assert_agree(resumed)
            assert resumed.parent is captured
            assert state.is_current_run_nested() is True
    assert get_current_run_scope() is None


def test_authority_rebind_replaces_the_ambient_handler_in_the_scope():
    granted = AuthoritySnapshot(
        permission_policy=None,
        yolo=False,
        sandbox_policy=SandboxPolicy(),
        hook_manager=None,
        tool_confirmation=None,
        approval_channel=None,
    )
    with ExitStack() as stack:
        run = _bind(stack, "later")
        with _bind_captured_approval(granted):
            assert state.get_current_tool_confirmation() is None
            assert state.get_current_approval_channel() is None
            assert get_current_run_scope() is not run
            # Everything else is the ambient run's.
            assert state.get_current_ui() is run.ui
        assert get_current_run_scope() is run
        _assert_agree(run)


def test_override_narrows_the_ambient_run_and_restores_it():
    with ExitStack() as stack:
        run = _bind(stack, "run")
        with override_run_scope(ui=None, tool_confirmation=None):
            assert state.get_current_ui() is None
            assert state.get_current_tool_confirmation() is None
            assert state.get_current_yolo() is True
        _assert_agree(run)


def test_override_outside_a_run_binds_a_scope_of_defaults_and_the_change():
    assert get_current_run_scope() is None
    assert state.get_current_ui() is None
    with override_run_scope(ui="ui"):  # type: ignore[arg-type]
        scope = get_current_run_scope()
        assert scope is not None
        assert state.get_current_ui() == "ui"
        # What nobody set reads as its default, as it does with no scope.
        assert state.get_current_yolo() is False
        assert state.get_current_turn_id() == ""
        assert state.get_current_agent_run_scope() == ""
        assert state.is_current_run_nested() is False
        with override_run_scope(yolo=True):
            assert state.get_current_ui() == "ui"
            assert state.get_current_yolo() is True
    assert get_current_run_scope() is None
    assert state.get_current_ui() is None


def test_a_scope_bound_outside_a_run_does_not_make_the_next_run_nested():
    with override_run_scope(turn_id="named-early"):
        with ExitStack() as stack:
            scope = _bind(stack, "run")
            assert scope.parent is None
            assert not state.is_current_run_nested()


def test_hook_thread_context_hides_what_belongs_to_the_callers_loop():
    with ExitStack() as stack:
        run = _bind(stack, "run")
        hooked = _copy_context_for_hook()
        assert hooked.run(state.get_current_ui) is None
        assert hooked.run(state.get_current_tool_confirmation) is None
        assert hooked.run(state.get_current_approval_channel) is None
        assert hooked.run(state.get_current_hook_manager) == "run-hooks"
        assert hooked.run(state.get_current_yolo) is True
        assert contextvars.copy_context().run(state.get_current_ui) is run.ui


def _assert_no_authority_up_the_chain(scope: RunScope | None) -> int:
    depth = 0
    while scope is not None:
        assert scope.ui is None
        assert scope.tool_confirmation is None
        assert scope.approval_channel is None
        scope, depth = scope.parent, depth + 1
    return depth


def test_hook_thread_context_hides_the_callers_authority_up_the_chain():
    with ExitStack() as outer:
        top = _bind(outer, "top")
        with ExitStack() as inner:
            child = _bind(inner, "child", nested=True)
            hooked = _copy_context_for_hook()
            scope = hooked.run(get_current_run_scope)
            assert _assert_no_authority_up_the_chain(scope) == 2
            assert hooked.run(state.is_current_run_nested) is True
            assert scope.parent.hook_manager == "top-hooks"
            assert child.parent is top and top.ui is not None


@pytest.mark.asyncio
async def test_inline_hook_hides_the_callers_authority_up_the_chain():
    seen: list[RunScope | None] = []

    async def hook(context):
        seen.append(get_current_run_scope())
        return HookResult()

    executor = ThreadPoolHookExecutor()
    try:
        with ExitStack() as outer:
            _bind(outer, "top")
            with ExitStack() as inner:
                child = _bind(inner, "child", nested=True)
                await executor.run_inline(hook, None, timeout=5)  # type: ignore[arg-type]
                assert get_current_run_scope() is child
        assert _assert_no_authority_up_the_chain(seen[0]) == 2
    finally:
        executor.shutdown()


def test_a_scope_compares_by_identity():
    with ExitStack() as stack:
        first = _bind(stack, "run", run_scope="same")
    with ExitStack() as stack:
        second = _bind(stack, "run", run_scope="same")
    assert first != second
