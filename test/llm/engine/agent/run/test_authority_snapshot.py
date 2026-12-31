"""Tests for capturing ambient authority (zrb.llm.engine.agent.run.authority_snapshot)."""

from __future__ import annotations

from unittest.mock import patch

from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.permission.policy import (
    PLAN_MODE_POLICY,
    PermissionPolicy,
    Rule,
)
from zrb.llm.capabilities.permission.state import (
    AgentMode,
    AgentModeState,
    current_agent_mode,
    current_permission_policy,
)
from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
from zrb.llm.capabilities.sandbox.state import current_sandbox_policy
from zrb.llm.contracts.shared.agent_state import override_run_scope
from zrb.llm.engine.agent.run.authority_snapshot import capture_current_authority
from zrb.util.contextvar_scope import scoped


def test_capture_defaults_when_nothing_bound():
    snapshot = capture_current_authority()
    assert snapshot.permission_policy is None
    assert snapshot.yolo is False
    assert snapshot.sandbox_policy is not None
    # The file-tool gate ships on since 2026-12-31; shell wrapping stays opt-in.
    assert snapshot.sandbox_policy.enabled is True


def test_capture_reads_bound_ambient_state():
    policy = PermissionPolicy(rules=(Rule("*", "deny"),))
    sandbox = SandboxPolicy(enabled=True)
    with (
        scoped(current_permission_policy, policy),
        override_run_scope(yolo=True),
        scoped(current_sandbox_policy, sandbox),
    ):
        snapshot = capture_current_authority()

    assert snapshot.permission_policy is policy
    assert snapshot.yolo is True
    assert snapshot.sandbox_policy is sandbox


def test_capture_uses_plan_mode_policy():
    with scoped(current_agent_mode, AgentModeState(mode=AgentMode.PLAN)):
        snapshot = capture_current_authority()

    assert snapshot.permission_policy is PLAN_MODE_POLICY


def test_capture_resolves_configured_sandbox_policy():
    sandbox = SandboxPolicy(enabled=True)
    with scoped(current_sandbox_policy, None):
        with patch(
            "zrb.llm.capabilities.sandbox.state.resolve_sandbox_policy_from_config",
            return_value=sandbox,
        ):
            snapshot = capture_current_authority()

    assert snapshot.sandbox_policy is sandbox


def test_capture_yolo_override_wins_over_ambient():
    with override_run_scope(yolo=True):
        snapshot = capture_current_authority(yolo_override=False)

    assert snapshot.yolo is False


def test_capture_yolo_override_none_falls_back_to_ambient():
    with override_run_scope(yolo=True):
        snapshot = capture_current_authority(yolo_override=None)

    assert snapshot.yolo is True


def test_capture_reads_bound_hook_manager():
    """A continuation starts after the parent's scope has exited, so the
    manager has to be captured here rather than inherited later."""
    manager = HookManager(search_dirs=[])
    with override_run_scope(hook_manager=manager):
        snapshot = capture_current_authority()

    assert snapshot.hook_manager is manager


def test_capture_hook_manager_is_none_when_no_run_is_bound():
    assert capture_current_authority().hook_manager is None
