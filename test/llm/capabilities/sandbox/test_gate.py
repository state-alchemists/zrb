"""Tests for the sandbox execution gate in ``zrb.llm.engine.agent.common``."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.sandbox import SandboxPolicy, current_sandbox_policy
from zrb.llm.capabilities.sandbox.state import (
    get_current_sandbox_policy,
    get_effective_sandbox_policy,
    sandbox_policy,
)
from zrb.llm.engine.agent.gates import sandbox_gate

# --- state ------------------------------------------------------------------


def test_effective_policy_follows_the_config_file_gate():
    """Nothing bound means the deployment's policy: files contained, shells not."""
    policy = get_effective_sandbox_policy()
    assert policy.enabled is True
    assert policy.os_shell == "off"


def test_explicit_policy_wins():
    policy = SandboxPolicy(enabled=True)
    token = current_sandbox_policy.set(policy)
    try:
        assert get_effective_sandbox_policy() is policy
    finally:
        current_sandbox_policy.reset(token)


def test_public_setters_and_getters_round_trip():
    policy = SandboxPolicy(enabled=True)
    with sandbox_policy(policy):
        assert get_current_sandbox_policy() is policy
    assert get_current_sandbox_policy() is None


def test_sandbox_policy_resets_on_exception():
    policy = SandboxPolicy(enabled=True)
    with pytest.raises(RuntimeError):
        with sandbox_policy(policy):
            assert get_current_sandbox_policy() is policy
            raise RuntimeError("boom")
    assert get_current_sandbox_policy() is None


# --- gate via create_safe_wrapper -------------------------------------------


def _enabled_policy(tmp_path, **kwargs):
    defaults = {
        "enabled": True,
        "writable_paths": (str(tmp_path / "proj"),),
        "deny_read_paths": (),
    }
    defaults.update(kwargs)
    return SandboxPolicy(**defaults)


@pytest.mark.asyncio
async def test_gate_inert_when_switched_off(tmp_path):
    """The off switch still means no gate: `enabled=False` runs the tool untouched."""
    from zrb.llm.engine.agent.common import create_safe_wrapper

    def mutate(path: str = ""):
        return "did it"

    tag(mutate, Capability.EDIT)
    wrapped = create_safe_wrapper(mutate)
    token = current_sandbox_policy.set(SandboxPolicy(enabled=False))
    try:
        result = await wrapped(path="/definitely/outside/file.txt")
    finally:
        current_sandbox_policy.reset(token)
    assert result.return_value == "did it"
    assert "blocked" not in result.metadata


@pytest.mark.asyncio
async def test_gate_blocks_edit_outside_writable_roots(tmp_path, outside_root):
    from zrb.llm.engine.agent.common import create_safe_wrapper

    calls = []

    def mutate(path: str = ""):
        calls.append(path)
        return "did it"

    tag(mutate, Capability.EDIT)
    wrapped = create_safe_wrapper(mutate)

    token = current_sandbox_policy.set(_enabled_policy(tmp_path))
    try:
        # tmp_path is inside the always-writable temp dir; target elsewhere.
        result = await wrapped(path=str(outside_root / "x.txt"))
    finally:
        current_sandbox_policy.reset(token)

    assert result.metadata.get("blocked") is True
    assert "Blocked by sandbox policy" in result.return_value
    assert calls == []  # never executed


@pytest.mark.asyncio
async def test_gate_allows_edit_inside_writable_roots(tmp_path):
    from zrb.llm.engine.agent.common import create_safe_wrapper

    (tmp_path / "proj").mkdir()

    def mutate(path: str = ""):
        return "did it"

    tag(mutate, Capability.EDIT)
    wrapped = create_safe_wrapper(mutate)

    token = current_sandbox_policy.set(_enabled_policy(tmp_path))
    try:
        result = await wrapped(path=str(tmp_path / "proj" / "x.txt"))
    finally:
        current_sandbox_policy.reset(token)

    assert result.return_value == "did it"
    assert "blocked" not in result.metadata


@pytest.mark.asyncio
async def test_gate_blocks_read_of_deny_root(tmp_path):
    from zrb.llm.engine.agent.common import create_safe_wrapper

    secrets = tmp_path / "secrets"
    secrets.mkdir()

    def read(path: str = ""):
        return "content"

    tag(read, Capability.READ)
    wrapped = create_safe_wrapper(read)

    policy = _enabled_policy(tmp_path, deny_read_paths=(str(secrets),))
    token = current_sandbox_policy.set(policy)
    try:
        result = await wrapped(path=str(secrets / "id_rsa"))
    finally:
        current_sandbox_policy.reset(token)

    assert result.metadata.get("blocked") is True


@pytest.mark.asyncio
async def test_gate_judges_a_directory_by_the_deny_roots_it_contains(tmp_path):
    """`Grep(path=parent)` would let ripgrep read a deny-read root's files
    before the per-file filter, so a path that contains one is refused; a
    sibling directory that contains none still runs."""
    from zrb.llm.engine.agent.common import create_safe_wrapper

    project = tmp_path / "proj"
    project.mkdir()
    secrets = tmp_path / "secrets"
    secrets.mkdir()

    def grep(pattern: str = "", path: str = ""):
        return "results"

    tag(grep, Capability.READ)
    wrapped = create_safe_wrapper(grep, name="Grep")
    policy = _enabled_policy(tmp_path, deny_read_paths=(str(secrets),))
    with sandbox_policy(policy):
        blocked = await wrapped(pattern="needle", path=str(tmp_path))
        sibling = await wrapped(pattern="needle", path=str(project))

    assert blocked.metadata.get("blocked") is True
    assert "contains the protected directory" in blocked.return_value
    assert "secrets" in blocked.return_value
    assert "blocked" not in sibling.metadata
    assert sibling.return_value == "results"


@pytest.mark.asyncio
async def test_gate_does_not_path_check_execute_tools(tmp_path):
    """Shell is the OS sandbox layer's territory, not argument inspection."""
    from zrb.llm.engine.agent.common import create_safe_wrapper

    def run(command: str = "", path: str = ""):
        return "ran"

    tag(run, Capability.EXECUTE)
    wrapped = create_safe_wrapper(run)

    token = current_sandbox_policy.set(_enabled_policy(tmp_path))
    try:
        result = await wrapped(command="rm -rf /", path="/outside/x")
    finally:
        current_sandbox_policy.reset(token)

    assert result.return_value == "ran"
    assert "blocked" not in result.metadata


@pytest.mark.asyncio
async def test_gate_write_checks_untagged_tools(tmp_path, outside_root):
    """UNKNOWN capability (e.g. MCP tools) is write-checked — safe by default."""
    from zrb.llm.engine.agent.common import create_safe_wrapper

    def mystery(path: str = ""):
        return "did it"

    wrapped = create_safe_wrapper(mystery)

    token = current_sandbox_policy.set(_enabled_policy(tmp_path))
    try:
        result = await wrapped(path=str(outside_root / "x.txt"))
    finally:
        current_sandbox_policy.reset(token)

    assert result.metadata.get("blocked") is True


@pytest.mark.asyncio
async def test_gate_blocks_escape_when_disallowed(tmp_path):
    from zrb.llm.engine.agent.common import create_safe_wrapper

    def run(command: str = "", dangerously_skip_sandbox: bool = False):
        return "ran"

    tag(run, Capability.EXECUTE)
    wrapped = create_safe_wrapper(run)

    policy = _enabled_policy(tmp_path, allow_escape=False)
    token = current_sandbox_policy.set(policy)
    try:
        result = await wrapped(command="ls", dangerously_skip_sandbox=True)
    finally:
        current_sandbox_policy.reset(token)

    assert result.metadata.get("blocked") is True
    assert "dangerously_skip_sandbox" in result.return_value


@pytest.mark.asyncio
async def test_gate_checks_exit_worktree_path(tmp_path, outside_root):
    """ExitWorktree's `worktree_path` arg is write-checked (ADR-0064)."""
    from zrb.llm.engine.agent.common import create_safe_wrapper

    def exit_worktree(worktree_path: str = "", keep_branch: bool = False):
        return "removed"

    tag(exit_worktree, Capability.EDIT)
    wrapped = create_safe_wrapper(exit_worktree)

    token = current_sandbox_policy.set(_enabled_policy(tmp_path))
    try:
        result = await wrapped(worktree_path=str(outside_root / "x.txt"))
    finally:
        current_sandbox_policy.reset(token)

    assert result.metadata.get("blocked") is True


@pytest.mark.asyncio
async def test_gate_allows_a_resume_whose_repository_is_read_only(
    tmp_path, outside_root
):
    """A resume lists worktrees and selects one; `cwd` is not a write there.

    A resume with an explicit writable list — the worktree allowed, the
    repository not — must not be refused for `cwd`; nothing is going to be
    written. Creating a worktree is judged by the tool itself, on the repository
    root git resolves from `cwd`.
    """
    from zrb.llm.engine.agent.common import create_safe_wrapper

    def enter_worktree(cwd: str = "", worktree_path: str = "", branch_name: str = ""):
        return "resumed"

    tag(enter_worktree, Capability.EDIT)
    wrapped = create_safe_wrapper(enter_worktree)
    project = tmp_path / "proj"
    project.mkdir()
    allowed = project / "worktree"
    allowed.mkdir()

    token = current_sandbox_policy.set(_enabled_policy(tmp_path))
    try:
        result = await wrapped(
            cwd=str(outside_root / "project"), worktree_path=str(allowed)
        )
    finally:
        current_sandbox_policy.reset(token)

    assert result.return_value == "resumed"
    assert "blocked" not in result.metadata


@pytest.mark.asyncio
async def test_gate_checks_enter_worktree_path(tmp_path, outside_root):
    """EnterWorktree's resume path is write-checked like ExitWorktree's path."""
    from zrb.llm.engine.agent.common import create_safe_wrapper

    def enter_worktree(worktree_path: str = ""):
        return "resumed"

    tag(enter_worktree, Capability.EDIT)
    wrapped = create_safe_wrapper(enter_worktree)

    token = current_sandbox_policy.set(_enabled_policy(tmp_path))
    try:
        result = await wrapped(worktree_path=str(outside_root / "x.txt"))
    finally:
        current_sandbox_policy.reset(token)

    assert result.metadata.get("blocked") is True


@pytest.mark.asyncio
async def test_gate_move_checks_src_and_dst(tmp_path, outside_root):
    from zrb.llm.engine.agent.common import create_safe_wrapper

    (tmp_path / "proj").mkdir()

    def move(src: str = "", dst: str = ""):
        return "moved"

    tag(move, Capability.EDIT)
    wrapped = create_safe_wrapper(move)

    token = current_sandbox_policy.set(_enabled_policy(tmp_path))
    try:
        # src inside, dst outside → blocked
        blocked = await wrapped(
            src=str(tmp_path / "proj" / "a.txt"),
            dst=str(outside_root / "x.txt"),
        )
        # both inside → allowed
        allowed = await wrapped(
            src=str(tmp_path / "proj" / "a.txt"),
            dst=str(tmp_path / "proj" / "b.txt"),
        )
    finally:
        current_sandbox_policy.reset(token)

    assert blocked.metadata.get("blocked") is True
    assert allowed.return_value == "moved"


# --- gate via explicit ctx.deps (ADR-0067) -----------------------------------


class _SessionUI:
    """The least a UI must be for the policy read: a tools role with a switch."""

    def __init__(self) -> None:
        self.tools = SimpleNamespace(sandbox_override=None)


def test_gate_follows_a_switch_flipped_after_the_turn_started(
    outside_root, monkeypatch
):
    """`deps=None` resolves the policy per call, so `/sandbox` reaches a running turn.

    The runner passes `None` unless the run was handed an explicit policy. This
    is what that buys: the gate reads the switch at the moment of the tool call,
    not at the moment the turn started, which is the only way a `/sandbox`
    typed mid-answer can contain the call that follows it.
    """
    from zrb.config.config import CFG
    from zrb.llm.contracts.shared.agent_state import override_run_scope

    monkeypatch.setattr(CFG, "LLM_SANDBOX_ENABLED", False)
    session = _SessionUI()
    ctx = SimpleNamespace(deps=None)
    args = {"path": str(outside_root / "x.txt")}

    with override_run_scope(ui=cast(Any, session)):
        allowed = sandbox_gate("mystery", Capability.EDIT, args, ctx)
        session.tools.sandbox_override = True
        blocked = sandbox_gate("mystery", Capability.EDIT, args, ctx)

    assert allowed is None
    assert blocked is not None and blocked.metadata.get("blocked") is True


def test_a_toggle_in_one_session_does_not_contain_another(outside_root, monkeypatch):
    """`/sandbox` is the conversation's choice, so it stops at its own session.

    Two chats share one process and one `CFG`. Writing the toggle into that
    config would let a session nobody typed into change its containment, so the
    switch is read from the session's own UI and the config is left alone.
    """
    from zrb.config.config import CFG
    from zrb.llm.contracts.shared.agent_state import override_run_scope

    monkeypatch.setattr(CFG, "LLM_SANDBOX_ENABLED", False)
    toggled, untouched = _SessionUI(), _SessionUI()
    ctx = SimpleNamespace(deps=None)
    args = {"path": str(outside_root / "x.txt")}

    with override_run_scope(ui=cast(Any, toggled)):
        toggled.tools.sandbox_override = True
        blocked = sandbox_gate("mystery", Capability.EDIT, args, ctx)

    with override_run_scope(ui=cast(Any, untouched)):
        allowed = sandbox_gate("mystery", Capability.EDIT, args, ctx)

    assert blocked is not None and blocked.metadata.get("blocked") is True
    assert allowed is None
    assert CFG.LLM_SANDBOX_ENABLED is False


def test_the_run_policy_is_asked_before_the_session_switch(monkeypatch):
    """A run given its own policy is what the status bar must print.

    `LLMTask(sandbox=True)` over a deployment that has it off contains every
    call it makes, and the session switch answers a different question — what
    `/sandbox` would ask for — so reading it first would badge the containment
    off exactly when the API-level setting is used.
    """
    from zrb.config.config import CFG
    from zrb.llm.capabilities.sandbox.state import is_sandbox_enabled_for

    monkeypatch.setattr(CFG, "LLM_SANDBOX_ENABLED", False)
    session = _SessionUI()
    session.tools.sandbox_override = False

    session.tools.sandbox_run_policy = True
    assert is_sandbox_enabled_for(session) is True

    session.tools.sandbox_run_policy = None
    assert is_sandbox_enabled_for(session) is False


def test_gate_uses_ctx_deps_policy_over_ambient(tmp_path, outside_root):
    """A `ctx.deps` policy wins over the ambient one.

    Ambient allows the target; only `ctx.deps` blocks it.
    """
    import os

    target = str(outside_root / "x.txt")
    ambient = _enabled_policy(tmp_path, writable_paths=(os.path.dirname(target),))
    deps_policy = _enabled_policy(tmp_path)  # writable_paths=tmp_path/proj only

    token = current_sandbox_policy.set(ambient)
    try:
        ctx = SimpleNamespace(deps=deps_policy)
        blocked = sandbox_gate("mystery", Capability.EDIT, {"path": target}, ctx)
    finally:
        current_sandbox_policy.reset(token)

    assert blocked is not None and blocked.metadata.get("blocked") is True


def test_gate_falls_back_to_ambient_when_ctx_deps_is_not_a_policy(tmp_path):
    """A `ctx.deps` that isn't a `SandboxPolicy` falls back to the ambient policy."""
    (tmp_path / "proj").mkdir()
    ambient = _enabled_policy(tmp_path)  # allows tmp_path/proj

    token = current_sandbox_policy.set(ambient)
    try:
        ctx = SimpleNamespace(deps=object())
        allowed = sandbox_gate(
            "mystery",
            Capability.EDIT,
            {"path": str(tmp_path / "proj" / "x.txt")},
            ctx,
        )
    finally:
        current_sandbox_policy.reset(token)

    assert allowed is None
