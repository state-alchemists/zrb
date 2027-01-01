"""Tests for SandboxPolicy construction and root resolution."""

from __future__ import annotations

import os
import platform
import tempfile

import pytest

from zrb.llm.capabilities.sandbox import (
    DEFAULT_DENY_READ_PATHS,
    SandboxPolicy,
    coerce_sandbox,
    resolve_sandbox_policy_from_config,
    resolved_deny_read_roots,
    resolved_workspace_roots,
    resolved_writable_roots,
)


class MockContext:
    def __init__(self):
        self.render_fn = lambda x: x

    def render(self, x):
        return self.render_fn(x)


@pytest.fixture
def mock_ctx():
    return MockContext()


# --- config resolution ----------------------------------------------------


def test_default_policy_is_one_switch_over_both_layers():
    """The shipped default: the sandbox is on, and one switch decides both layers."""
    policy = resolve_sandbox_policy_from_config()
    assert policy.enabled is True
    assert policy.fallback == "warn"
    assert policy.allow_escape is True
    assert policy.writable_paths == ()
    assert len(policy.deny_read_paths) == len(DEFAULT_DENY_READ_PATHS)


def test_env_enables_sandbox(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SANDBOX_ENABLED", "true")
    monkeypatch.setenv("ZRB_LLM_SANDBOX_FALLBACK", "deny")
    monkeypatch.setenv("ZRB_LLM_SANDBOX_ALLOW_ESCAPE_ENABLED", "false")
    policy = resolve_sandbox_policy_from_config()
    assert policy.enabled is True
    assert policy.fallback == "deny"
    assert policy.allow_escape is False


def test_env_fallback_is_normalized(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SANDBOX_FALLBACK", " Deny ")
    policy = resolve_sandbox_policy_from_config()
    assert policy.fallback == "deny"


def test_env_fallback_rejects_an_unknown_choice(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SANDBOX_FALLBACK", "denied")
    with pytest.raises(ValueError, match="warn, deny"):
        resolve_sandbox_policy_from_config()


def test_env_writable_paths_path_list_expands_user(monkeypatch):
    monkeypatch.setenv(
        "ZRB_LLM_SANDBOX_WRITABLE_PATHS", os.pathsep.join(["~/proj", "/var/data"])
    )
    policy = resolve_sandbox_policy_from_config()
    assert os.path.expanduser("~/proj") in policy.writable_paths
    assert "/var/data" in policy.writable_paths


def test_env_deny_read_paths_replaces_default(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SANDBOX_DENY_READ_PATHS", "/etc/secrets")
    policy = resolve_sandbox_policy_from_config()
    assert policy.deny_read_paths == ("/etc/secrets",)


# --- coerce_sandbox -------------------------------------------------------


def test_coerce_none_is_none(mock_ctx):
    assert coerce_sandbox(mock_ctx, None) is None


def test_coerce_instance_passthrough(mock_ctx):
    policy = SandboxPolicy(enabled=True)
    assert coerce_sandbox(mock_ctx, policy) is policy


def test_coerce_bool_forces_enabled(mock_ctx):
    assert coerce_sandbox(mock_ctx, True).enabled is True
    assert coerce_sandbox(mock_ctx, False).enabled is False


def test_coerce_bool_attr_string_true(mock_ctx):
    assert coerce_sandbox(mock_ctx, "true").enabled is True
    assert coerce_sandbox(mock_ctx, "false").enabled is False


def test_coerce_bool_attr_callable(mock_ctx):
    assert coerce_sandbox(mock_ctx, lambda ctx: True).enabled is True
    assert coerce_sandbox(mock_ctx, lambda ctx: False).enabled is False


def test_coerce_bool_attr_unrecognized_string_raises(mock_ctx):
    with pytest.raises(Exception, match="Cannot infer boolean value"):
        coerce_sandbox(mock_ctx, "bogus")


# --- resolved_writable_roots ----------------------------------------------


def test_auto_writable_roots_are_cwd_and_tempdir():
    policy = SandboxPolicy(enabled=True)
    roots = resolved_writable_roots(policy)
    assert os.path.realpath(os.getcwd()) in roots
    assert os.path.realpath(tempfile.gettempdir()) in roots


def test_auto_writable_roots_include_the_caches_a_build_writes_to(
    monkeypatch, tmp_path
):
    """A contained `npm install` or `cargo build` still has to write its cache."""
    cache = tmp_path / ".npm"
    cache.mkdir()
    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.policy.DEFAULT_CACHE_ROOTS", (str(cache),)
    )
    assert os.path.realpath(str(cache)) in resolved_writable_roots(
        SandboxPolicy(enabled=True)
    )


def test_a_cache_root_this_machine_lacks_is_created_before_binding(
    monkeypatch, tmp_path
):
    """A first `npm install` has no `~/.npm`, and an absent root cannot be bound.

    Only `ensure_dirs=True` on an enabled policy creates it; read-only callers
    and disabled policies leave the filesystem untouched.
    """
    absent = tmp_path / "never-used-toolchain" / "cache"
    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.policy.DEFAULT_CACHE_ROOTS", (str(absent),)
    )
    # Default read-only query does not create the directory.
    assert os.path.realpath(str(absent)) in resolved_writable_roots(
        SandboxPolicy(enabled=True)
    )
    assert not absent.exists()
    # Disabled policy never creates directories even with ensure_dirs=True.
    resolved_writable_roots(SandboxPolicy(enabled=False), ensure_dirs=True)
    assert not absent.exists()
    # Enabled policy with ensure_dirs=True (used right before OS launch) creates it.
    assert os.path.realpath(str(absent)) in resolved_writable_roots(
        SandboxPolicy(enabled=True), ensure_dirs=True
    )
    assert absent.is_dir()


def test_auto_writable_roots_include_go_mod_cache_and_darwin_library_caches(
    monkeypatch, tmp_path
):
    """Go module cache joins everywhere; ~/Library/Caches joins on Darwin only."""
    home = tmp_path / "home"
    home.mkdir()
    # `expanduser` reads HOME on POSIX and USERPROFILE on Windows.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.policy.platform.system", lambda: "Linux"
    )
    linux_roots = resolved_writable_roots(SandboxPolicy(enabled=True))
    assert os.path.realpath(str(home / "go" / "pkg" / "mod")) in linux_roots
    assert os.path.realpath(str(home / "Library" / "Caches")) not in linux_roots

    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.policy.platform.system", lambda: "Darwin"
    )
    darwin_roots = resolved_writable_roots(SandboxPolicy(enabled=True))
    assert os.path.realpath(str(home / "go" / "pkg" / "mod")) in darwin_roots
    assert os.path.realpath(str(home / "Library" / "Caches")) in darwin_roots


def test_auto_writable_roots_include_notes_dir_but_explicit_list_does_not(
    monkeypatch, tmp_path, outside_root
):
    """Notes dir is writable in automatic mode (matching chat auto-approvals)."""
    notes_dir = str(outside_root / "llm-notes")
    monkeypatch.setenv("ZRB_LLM_NOTES_DIR", notes_dir)
    assert os.path.realpath(notes_dir) in resolved_writable_roots(
        SandboxPolicy(enabled=True)
    )
    assert os.path.realpath(notes_dir) not in resolved_writable_roots(
        SandboxPolicy(enabled=True, writable_paths=(str(tmp_path / "proj"),))
    )


def test_resolved_workspace_roots_excludes_caches_and_never_creates_dirs(
    monkeypatch, tmp_path
):
    """Read-only hooks get cwd, worktree, and temp without caches or mkdirs."""
    absent = tmp_path / "never-created-cache"
    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.policy.DEFAULT_CACHE_ROOTS", (str(absent),)
    )
    roots = resolved_workspace_roots(SandboxPolicy(enabled=True))
    assert os.path.realpath(os.getcwd()) in roots
    assert os.path.realpath(tempfile.gettempdir()) in roots
    assert os.path.realpath(str(absent)) not in roots
    assert not absent.exists()


def test_auto_writable_roots_hold_no_path_directory_and_no_app_state():
    """An automatic writable root is somewhere a file can be planted and run.

    `~/.local`, `~/.cargo` and `~/.rustup` all carry `bin` directories on the
    usual `PATH`, so they are not automatic: a deployment that needs them says
    so in `ZRB_LLM_SANDBOX_WRITABLE_PATHS`.
    """
    from zrb.llm.capabilities.sandbox.policy import DEFAULT_CACHE_ROOTS

    names = {os.path.expanduser(root) for root in DEFAULT_CACHE_ROOTS}
    for excluded in ("~/.local", "~/.cargo", "~/.rustup"):
        assert os.path.expanduser(excluded) not in names


def test_a_cache_that_resolves_to_the_root_is_not_a_writable_root(
    monkeypatch, tmp_path
):
    """`~/.cache -> /` must not hand over the filesystem after bwrap binds it.

    `realpath` follows the link, so the automatic set would otherwise gain `/`.
    """
    home = tmp_path / "home"
    home.mkdir()
    (home / ".cache").symlink_to("/")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.policy.DEFAULT_CACHE_ROOTS",
        (str(home / ".cache"),),
    )

    roots = resolved_writable_roots(SandboxPolicy(enabled=True))
    assert os.path.realpath("/") not in roots


def test_an_explicit_writable_list_gets_no_cache_roots(monkeypatch, tmp_path):
    """An explicit list is the user's boundary, so the caches stay out of it."""
    cache = tmp_path / ".npm"
    cache.mkdir()
    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.policy.DEFAULT_CACHE_ROOTS", (str(cache),)
    )
    roots = resolved_writable_roots(
        SandboxPolicy(enabled=True, writable_paths=(str(tmp_path / "proj"),))
    )
    assert os.path.realpath(str(cache)) not in roots


def test_auto_writable_roots_follow_the_process_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    roots = resolved_writable_roots(SandboxPolicy(enabled=True))
    assert os.path.realpath(str(tmp_path)) in roots


def test_auto_writable_roots_include_the_configured_worktree_dir(
    monkeypatch, outside_root
):
    """A worktree lives outside the checkout, so the automatic set adds it.

    Without it, sandboxing on with the default settings refused
    `EnterWorktree`'s own destination before `git worktree add` ran.
    """
    worktree_dir = str(outside_root / "wt")
    monkeypatch.setenv("ZRB_LLM_WORKTREE_DIR", worktree_dir)
    roots = resolved_writable_roots(SandboxPolicy(enabled=True))
    assert os.path.realpath(worktree_dir) in roots


def test_an_explicit_writable_list_does_not_add_the_worktree_dir(
    monkeypatch, tmp_path, outside_root
):
    """An explicit list is the user's boundary, so it stays exact."""
    project = str(tmp_path / "project")
    worktree_dir = str(outside_root / "wt")
    monkeypatch.setenv("ZRB_LLM_WORKTREE_DIR", worktree_dir)
    roots = resolved_writable_roots(
        SandboxPolicy(enabled=True, writable_paths=(project,))
    )
    assert os.path.realpath(worktree_dir) not in roots


def test_darwin_auto_roots_include_private_tmp():
    if platform.system() != "Darwin":
        return
    policy = SandboxPolicy(enabled=True)
    assert "/private/tmp" in resolved_writable_roots(policy)


def test_explicit_writable_roots_are_realpathed_and_deduped(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(target), str(link), str(target))
    )
    roots = resolved_writable_roots(policy)
    assert roots[0] == os.path.realpath(str(target))
    assert roots.count(os.path.realpath(str(target))) == 1
    # cwd is NOT writable when explicit roots are pinned…
    assert os.path.realpath(os.getcwd()) not in roots


def test_tempdir_always_writable_even_with_explicit_roots(tmp_path):
    # …but the temp dir always is — the shell PID-tracking wrapper writes there
    # from inside the sandbox.
    policy = SandboxPolicy(enabled=True, writable_paths=(str(tmp_path),))
    roots = resolved_writable_roots(policy)
    assert os.path.realpath(tempfile.gettempdir()) in roots


# --- resolved_deny_read_roots ----------------------------------------------


def test_deny_read_roots_drop_missing_entries(tmp_path):
    existing = tmp_path / "secrets"
    existing.mkdir()
    policy = SandboxPolicy(
        enabled=True,
        deny_read_paths=(str(existing), str(tmp_path / "does-not-exist")),
    )
    assert resolved_deny_read_roots(policy) == (os.path.realpath(str(existing)),)
