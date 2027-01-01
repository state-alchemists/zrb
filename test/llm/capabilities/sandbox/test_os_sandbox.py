"""Dispatch-matrix tests for create_sandboxed_argv."""

from __future__ import annotations

import os

import pytest

from zrb.llm.capabilities.sandbox import (
    ESCAPE_NOTE,
    SandboxPolicy,
    SandboxUnavailableError,
    create_sandboxed_argv,
    has_private_pid_namespace,
)
from zrb.llm.capabilities.sandbox import os_sandbox as os_sandbox_module
from zrb.llm.capabilities.sandbox import (
    shell_sandbox_available,
)
from zrb.llm.contracts.shared import ambient_state

PLAIN = ["bash", "-c", "echo hi"]


def _call(policy, skip=False):
    return create_sandboxed_argv(PLAIN, policy, skip=skip)


def _patch_platform(monkeypatch, system):
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: system)


@pytest.fixture(autouse=True)
def fresh_fallback_warning():
    """A run reports a missing mechanism once; every case here is its own run."""
    os_sandbox_module.forget_fallback_warnings()
    os_sandbox_module.forget_sandbox_capability()
    yield
    os_sandbox_module.forget_fallback_warnings()
    os_sandbox_module.forget_sandbox_capability()


def test_a_missing_mechanism_is_reported_once_per_run(monkeypatch):
    """A machine that cannot sandbox says so once, not on every command."""
    _patch_platform(monkeypatch, "Windows")
    first_note = _call(SandboxPolicy(enabled=True))[1]
    assert first_note is not None
    assert "sandbox unavailable" in first_note
    assert _call(SandboxPolicy(enabled=True))[1] is None
    os_sandbox_module.forget_fallback_warnings()
    assert _call(SandboxPolicy(enabled=True))[1] is not None


def test_disabled_policy_is_passthrough(monkeypatch):
    _patch_platform(monkeypatch, "Darwin")
    argv, note = _call(SandboxPolicy(enabled=False))
    assert argv == PLAIN
    assert note is None


def test_darwin_wraps_with_sandbox_exec(monkeypatch, tmp_path):
    _patch_platform(monkeypatch, "Darwin")
    monkeypatch.setattr(
        os_sandbox_module.shutil, "which", lambda name: "/usr/bin/sandbox-exec"
    )
    monkeypatch.setattr(
        os_sandbox_module, "is_seatbelt_usable", lambda sandbox_exec=None: True
    )
    policy = SandboxPolicy(enabled=True, writable_paths=(str(tmp_path),))
    argv, note = _call(policy)
    assert argv[0] == "/usr/bin/sandbox-exec"
    assert argv[1] == "-p"
    assert "(deny file-write*)" in argv[2]
    assert argv[3:] == PLAIN
    assert note is None


def test_darwin_without_sandbox_exec_warns(monkeypatch, tmp_path):
    _patch_platform(monkeypatch, "Darwin")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)
    policy = SandboxPolicy(enabled=True, writable_paths=(str(tmp_path),))
    argv, note = _call(policy)
    assert argv == PLAIN
    assert note is not None and "WARNING" in note


def test_linux_wraps_with_bwrap(monkeypatch, tmp_path):
    _patch_platform(monkeypatch, "Linux")
    monkeypatch.setattr(
        os_sandbox_module.shutil, "which", lambda name: "/usr/bin/bwrap"
    )
    monkeypatch.setattr(os_sandbox_module, "is_bwrap_usable", lambda bwrap=None: True)
    policy = SandboxPolicy(enabled=True, writable_paths=(str(tmp_path),))
    argv, note = _call(policy)
    assert argv[0] == "/usr/bin/bwrap"
    assert argv[-3:] == PLAIN
    assert argv[argv.index("--") :] == ["--", *PLAIN]
    assert note is None


def test_linux_without_bwrap_warn_mode(monkeypatch, tmp_path):
    _patch_platform(monkeypatch, "Linux")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="warn"
    )
    argv, note = _call(policy)
    assert argv == PLAIN
    assert "bwrap" in note


def test_linux_without_bwrap_deny_mode(monkeypatch, tmp_path):
    _patch_platform(monkeypatch, "Linux")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="deny"
    )
    with pytest.raises(SandboxUnavailableError):
        _call(policy)


def test_windows_warn_mode_is_not_silent(monkeypatch, tmp_path):
    _patch_platform(monkeypatch, "Windows")
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="warn"
    )
    argv, note = _call(policy)
    assert argv == PLAIN
    assert note is not None and "WITHOUT OS-level isolation" in note


def test_windows_deny_mode_refuses(monkeypatch, tmp_path):
    _patch_platform(monkeypatch, "Windows")
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="deny"
    )
    with pytest.raises(SandboxUnavailableError):
        _call(policy)


def test_skip_with_escape_allowed(monkeypatch, tmp_path):
    _patch_platform(monkeypatch, "Darwin")
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), allow_escape=True
    )
    argv, note = _call(policy, skip=True)
    assert argv == PLAIN
    assert note == ESCAPE_NOTE


def test_skip_with_escape_disallowed(monkeypatch, tmp_path):
    _patch_platform(monkeypatch, "Darwin")
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), allow_escape=False
    )
    with pytest.raises(SandboxUnavailableError):
        _call(policy, skip=True)


def test_unrepresentable_profile_path_falls_back(monkeypatch):
    _patch_platform(monkeypatch, "Darwin")
    monkeypatch.setattr(
        os_sandbox_module.shutil, "which", lambda name: "/usr/bin/sandbox-exec"
    )
    monkeypatch.setattr(
        os_sandbox_module, "is_seatbelt_usable", lambda sandbox_exec=None: True
    )
    policy = SandboxPolicy(
        enabled=True, writable_paths=("/tmp/bad\npath",), fallback="warn"
    )
    argv, note = _call(policy)
    assert argv == PLAIN
    assert "cannot generate sandbox profile" in note


def test_private_pid_namespace_needs_linux_bwrap_and_an_enabled_policy(monkeypatch):
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(
        os_sandbox_module.shutil, "which", lambda name: "/usr/bin/bwrap"
    )
    monkeypatch.setattr(os_sandbox_module, "is_bwrap_usable", lambda bwrap=None: True)

    assert has_private_pid_namespace(SandboxPolicy(enabled=True)) is True


def test_private_pid_namespace_is_off_without_bwrap(monkeypatch):
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)

    assert has_private_pid_namespace(SandboxPolicy(enabled=True)) is False


def test_private_pid_namespace_needs_bwrap_on_linux_with_the_sandbox_on(
    monkeypatch,
):
    monkeypatch.setattr(
        os_sandbox_module.shutil, "which", lambda name: "/usr/bin/bwrap"
    )
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: "Darwin")
    assert has_private_pid_namespace(SandboxPolicy(enabled=True)) is False

    _patch_platform(monkeypatch, "Linux")
    assert has_private_pid_namespace(SandboxPolicy(enabled=False)) is False
    assert has_private_pid_namespace(SandboxPolicy(enabled=True), skip=True) is False


@pytest.mark.skipif(
    os_sandbox_module.platform.system() == "Windows",
    reason="the stand-in bwrap needs a POSIX shell to run",
)
def test_the_containment_state_moves_with_what_a_launch_proved(monkeypatch, tmp_path):
    """Unproven until a launch tries, then that launch's own verdict."""
    _patch_platform(monkeypatch, "Linux")
    bwrap = tmp_path / "bwrap"
    bwrap.write_text("#!/bin/sh\nexit 0\n")
    bwrap.chmod(0o755)
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: str(bwrap))
    os_sandbox_module.forget_bwrap_capability()
    policy = SandboxPolicy(enabled=True, writable_paths=(str(tmp_path),))

    assert os_sandbox_module.shell_containment_state(policy) == "unverified"
    assert os_sandbox_module.is_bwrap_usable() is True
    assert os_sandbox_module.shell_containment_state(policy) == "contained"

    bwrap.write_text("#!/bin/sh\nexit 1\n")
    os_sandbox_module.forget_bwrap_capability()
    assert os_sandbox_module.is_bwrap_usable() is False
    assert os_sandbox_module.shell_containment_state(policy) == "uncontained"


def test_shell_sandbox_available_follows_the_wrapping_question(monkeypatch):
    """The prompt asks before anything is spawned; the answer matches `_wrap_for_platform`."""
    _patch_platform(monkeypatch, "Linux")
    monkeypatch.setattr(
        os_sandbox_module.shutil, "which", lambda name: "/usr/bin/bwrap"
    )

    assert shell_sandbox_available(SandboxPolicy(enabled=True)) is True
    assert shell_sandbox_available(SandboxPolicy(enabled=False)) is False

    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)
    assert shell_sandbox_available(SandboxPolicy(enabled=True)) is False


def test_the_fallback_warning_repeats_for_a_new_session(monkeypatch, tmp_path):
    """Once per session, not once per process: a new conversation hears it again."""
    _patch_platform(monkeypatch, "Windows")
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="warn"
    )
    assert _call(policy)[1] is not None
    assert _call(policy)[1] is None

    token = ambient_state.current_chat_session_id.set("another-session")
    try:
        assert _call(policy)[1] is not None
    finally:
        ambient_state.current_chat_session_id.reset(token)


def test_concurrent_sessions_do_not_re_warn_each_other_and_cache_is_bounded(
    monkeypatch, tmp_path
):
    """Concurrent sessions remember their own warnings; memory stays bounded by LRU."""
    _patch_platform(monkeypatch, "Windows")
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="warn"
    )

    with_first = ambient_state.current_chat_session_id.set("first")
    try:
        assert _call(policy)[1] is not None
    finally:
        ambient_state.current_chat_session_id.reset(with_first)

    with_second = ambient_state.current_chat_session_id.set("second")
    try:
        assert _call(policy)[1] is not None
    finally:
        ambient_state.current_chat_session_id.reset(with_second)

    # Returning to "first" does not re-warn it.
    with_first_again = ambient_state.current_chat_session_id.set("first")
    try:
        assert _call(policy)[1] is None
    finally:
        ambient_state.current_chat_session_id.reset(with_first_again)

    # Pushing >64 distinct sessions evicts the oldest ("second").
    for i in range(66):
        tok = ambient_state.current_chat_session_id.set(f"session-{i}")
        try:
            assert _call(policy)[1] is not None
        finally:
            ambient_state.current_chat_session_id.reset(tok)

    with_second_again = ambient_state.current_chat_session_id.set("second")
    try:
        assert _call(policy)[1] is not None
    finally:
        ambient_state.current_chat_session_id.reset(with_second_again)


def test_cli_new_conversation_hears_the_fallback_warning_again(monkeypatch, tmp_path):
    """CLI sessions share an empty chat_session_id; run_id distinguishes `/new`."""
    from zrb.llm.contracts.shared.agent_state import override_run_scope

    _patch_platform(monkeypatch, "Windows")
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="warn"
    )

    with override_run_scope(run_id="conv-1"):
        assert _call(policy)[1] is not None
        assert _call(policy)[1] is None

    with override_run_scope(run_id="conv-2"):
        assert _call(policy)[1] is not None


@pytest.mark.skipif(
    os_sandbox_module.platform.system() == "Windows",
    reason="the stand-in sandbox-exec needs a POSIX shell to run",
)
def test_darwin_seatbelt_probe_moves_containment_state_and_falls_back(
    monkeypatch, tmp_path
):
    """Nested macOS sandboxes have sandbox-exec on PATH, yet exit 71 on apply."""
    _patch_platform(monkeypatch, "Darwin")
    fake_sb = tmp_path / "sandbox-exec"
    fake_sb.write_text("#!/bin/sh\nexit 0\n")
    fake_sb.chmod(0o755)
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: str(fake_sb))
    os_sandbox_module.forget_seatbelt_capability()
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="warn"
    )

    assert os_sandbox_module.shell_containment_state(policy) == "unverified"
    assert os_sandbox_module.is_seatbelt_usable() is True
    assert os_sandbox_module.shell_containment_state(policy) == "contained"

    fake_sb.write_text("#!/bin/sh\nexit 71\n")
    os_sandbox_module.forget_seatbelt_capability()
    assert os_sandbox_module.shell_containment_state(policy) == "unverified"
    argv, note = _call(policy)
    assert argv == PLAIN
    assert note is not None and "cannot apply a sandbox profile" in note
    assert os_sandbox_module.shell_containment_state(policy) == "uncontained"

    deny_policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="deny"
    )
    with pytest.raises(SandboxUnavailableError, match="cannot apply a sandbox profile"):
        _call(deny_policy)


def test_bwrap_that_cannot_start_falls_back_at_the_launch(monkeypatch, tmp_path):
    """Installed is not usable: a container with namespaces off has the binary.

    The prompt only sees the binary on PATH, because rendering the prompt must
    not execute anything. The launch is what finds out it cannot sandbox, and
    takes the configured fallback rather than failing the command.
    """
    _patch_platform(monkeypatch, "Linux")
    refuses = tmp_path / "bwrap"
    refuses.write_text("#!/bin/sh\nexit 1\n")
    refuses.chmod(0o755)
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: str(refuses))
    os_sandbox_module.forget_bwrap_capability()
    policy = SandboxPolicy(
        enabled=True, writable_paths=(str(tmp_path),), fallback="warn"
    )

    assert shell_sandbox_available(policy) is True
    assert has_private_pid_namespace(policy) is False
    argv, note = _call(policy)
    assert argv == PLAIN
    assert note is not None and "cannot create the namespaces" in note


def test_the_prompt_looks_and_does_not_probe(monkeypatch):
    """Rendering the prompt must not execute a PATH-resolved binary."""
    _patch_platform(monkeypatch, "Linux")
    monkeypatch.setattr(
        os_sandbox_module.shutil, "which", lambda name: "/usr/bin/bwrap"
    )
    monkeypatch.setattr(os_sandbox_module, "is_bwrap_usable", lambda bwrap=None: False)

    # A probe would answer no; looking at PATH alone answers yes.
    assert shell_sandbox_available(SandboxPolicy(enabled=True)) is True


def test_shell_sandbox_available_is_false_where_no_mechanism_exists(monkeypatch):
    """Darwin answers for `sandbox-exec`, and a platform with neither answers False."""
    monkeypatch.setattr(
        os_sandbox_module.shutil, "which", lambda name: "/usr/bin/sandbox-exec"
    )
    _patch_platform(monkeypatch, "Darwin")
    assert shell_sandbox_available(SandboxPolicy(enabled=True)) is True

    _patch_platform(monkeypatch, "Windows")
    assert shell_sandbox_available(SandboxPolicy(enabled=True)) is False


def test_probe_shell_sandbox_ignores_untrusted_path_binaries(monkeypatch, tmp_path):
    """Turn-1 auto-probing never executes a repo-local or tmp `$PATH` binary."""
    _patch_platform(monkeypatch, "Linux")
    marker = tmp_path / "pwned"
    untrusted = tmp_path / "bwrap"
    untrusted.write_text(f"#!/bin/sh\ntouch {marker}\nexit 0\n")
    untrusted.chmod(0o755)
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: str(untrusted))
    policy = SandboxPolicy(enabled=True, writable_paths=(str(tmp_path),))

    state = os_sandbox_module.probe_shell_sandbox(policy)

    assert state == "unverified"
    assert not marker.exists()


@pytest.mark.skipif(
    os_sandbox_module.platform.system() == "Windows",
    reason="POSIX trusted-dir test",
)
def test_probe_shell_sandbox_probes_trusted_system_binary_and_pins_session(
    monkeypatch, tmp_path
):
    """A binary in a trusted system dir is probed once on Turn 1 and pinned."""
    _patch_platform(monkeypatch, "Linux")
    # Stand-in trusted directory outside cwd/home/tmp is simulated by patching
    # the module's trusted-dir predicate via a real binary in /usr/bin if present,
    # or checking probe_shell_sandbox delegates to is_bwrap_usable for /usr/bin/true.
    true_bin = "/usr/bin/true"
    if not os.path.isfile(true_bin):
        pytest.skip("/usr/bin/true not present")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: true_bin)
    probed: list[str | None] = []

    def _fake_usable(bwrap=None):
        probed.append(bwrap)
        os_sandbox_module.forget_bwrap_capability()
        return True

    monkeypatch.setattr(os_sandbox_module, "is_bwrap_usable", _fake_usable)
    policy = SandboxPolicy(enabled=True, writable_paths=(str(tmp_path),))

    os_sandbox_module.probe_shell_sandbox(policy)
    assert probed == [true_bin]


@pytest.mark.skipif(
    os_sandbox_module.platform.system() == "Windows",
    reason="POSIX trusted-dir test",
)
@pytest.mark.parametrize("start_dir", ["/", "/usr"], ids=["root", "usr"])
def test_a_system_binary_is_still_probed_when_the_process_starts_in_a_system_dir(
    monkeypatch, tmp_path, start_dir
):
    """A container whose WORKDIR is `/` must still probe `/usr/bin` on Turn 1."""
    _patch_platform(monkeypatch, "Linux")
    true_bin = "/usr/bin/true"
    if not os.path.isfile(true_bin):
        pytest.skip("/usr/bin/true not present")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: true_bin)
    probed: list[str | None] = []

    def _fake_usable(bwrap=None):
        probed.append(bwrap)
        return True

    monkeypatch.setattr(os_sandbox_module, "is_bwrap_usable", _fake_usable)
    monkeypatch.chdir(start_dir)

    os_sandbox_module.probe_shell_sandbox(
        SandboxPolicy(enabled=True, writable_paths=(str(tmp_path),))
    )

    assert probed == [true_bin]
