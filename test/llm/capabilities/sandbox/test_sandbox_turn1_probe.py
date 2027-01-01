"""The Turn-1 probe, and the containment change the live context reports."""

from __future__ import annotations

import os
import stat

import pytest

from zrb.llm.capabilities.sandbox import SandboxPolicy
from zrb.llm.capabilities.sandbox import os_sandbox as os_sandbox_module
from zrb.llm.capabilities.sandbox import shell_sandbox_available


def _patch_platform(monkeypatch, system):
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: system)


@pytest.fixture(autouse=True)
def fresh_capability_cache():
    """A run reports a missing mechanism once; every case here is its own run."""
    os_sandbox_module.forget_fallback_warnings()
    os_sandbox_module.forget_sandbox_capability()
    yield
    os_sandbox_module.forget_fallback_warnings()
    os_sandbox_module.forget_sandbox_capability()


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
    reason="POSIX ownership rule",
)
def test_a_trusted_dir_binary_the_user_owns_is_never_probed(monkeypatch):
    """A file planted in a user-owned trusted dir must not run before approval."""
    _patch_platform(monkeypatch, "Linux")
    # A stand-in path inside a trusted directory, and never a real file: realpath
    # leaves a missing path alone, so the ownership the fake below reports is what
    # decides — no runner's own binary layout can change the answer.
    binary = "/usr/bin/zrb-probe-stand-in"
    if not os.path.isdir("/usr/bin"):
        pytest.skip("/usr/bin not present")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: binary)
    probed: list[str | None] = []

    def _fake_usable(bwrap=None):
        probed.append(bwrap)
        os_sandbox_module.forget_bwrap_capability()
        return True

    monkeypatch.setattr(os_sandbox_module, "is_bwrap_usable", _fake_usable)
    real_stat = os.stat

    def _stat_as(uid, mode):
        def _stat(path, *args, **kwargs):
            if os.fspath(path) == binary:
                return os.stat_result((mode, 0, 0, 1, uid, 0, 0, 0, 0, 0))
            return real_stat(path, *args, **kwargs)

        return _stat

    policy = SandboxPolicy(enabled=True)

    # Owned by the user, the way a package manager's prefix is: planted, not trusted.
    monkeypatch.setattr(
        os_sandbox_module.os, "stat", _stat_as(501, stat.S_IFREG | 0o755)
    )
    assert os_sandbox_module.probe_shell_sandbox(policy) == "unverified"
    assert probed == []

    # Root-owned but writable by group and others: still not trusted.
    monkeypatch.setattr(os_sandbox_module.os, "stat", _stat_as(0, stat.S_IFREG | 0o775))
    assert os_sandbox_module.probe_shell_sandbox(policy) == "unverified"
    assert probed == []

    # A symlink is not a regular file, whatever it points at.
    monkeypatch.setattr(os_sandbox_module.os, "stat", _stat_as(0, stat.S_IFLNK | 0o777))
    assert os_sandbox_module.probe_shell_sandbox(policy) == "unverified"
    assert probed == []

    # Root-owned, group and others only reading: the one shape the probe runs.
    monkeypatch.setattr(os_sandbox_module.os, "stat", _stat_as(0, stat.S_IFREG | 0o755))
    os_sandbox_module.probe_shell_sandbox(policy)
    assert probed == [binary]


@pytest.mark.skipif(
    os_sandbox_module.platform.system() == "Windows",
    reason="POSIX ownership rule",
)
@pytest.mark.parametrize(
    "unlocked_dir, uid, mode",
    [
        # The trusted dir itself is the user's, as a package manager's prefix is.
        ("/usr/bin", 501, stat.S_IFDIR | 0o755),
        # Root's, but anyone may rename an entry in it.
        ("/usr/bin", 0, stat.S_IFDIR | 0o777),
        # A directory higher up: whoever writes it can replace what is below.
        ("/usr", 501, stat.S_IFDIR | 0o755),
    ],
)
def test_a_root_owned_binary_under_a_writable_dir_is_never_probed(
    monkeypatch, unlocked_dir, uid, mode
):
    """A file someone else can swap between the check and the run must not run."""
    _patch_platform(monkeypatch, "Linux")
    binary = "/usr/bin/zrb-probe-stand-in"
    if not os.path.isdir("/usr/bin"):
        pytest.skip("/usr/bin not present")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: binary)
    probed: list[str | None] = []

    def _fake_usable(bwrap=None):
        probed.append(bwrap)
        os_sandbox_module.forget_bwrap_capability()
        return True

    monkeypatch.setattr(os_sandbox_module, "is_bwrap_usable", _fake_usable)
    real_stat = os.stat

    def _stat(path, *args, **kwargs):
        path = os.fspath(path)
        if path == binary:
            return os.stat_result((stat.S_IFREG | 0o755, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        if path == unlocked_dir:
            return os.stat_result((mode, 0, 0, 1, uid, 0, 0, 0, 0, 0))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os_sandbox_module.os, "stat", _stat)

    state = os_sandbox_module.probe_shell_sandbox(SandboxPolicy(enabled=True))

    assert state == "unverified"
    assert probed == []


def test_a_containment_change_is_reported_once_in_the_live_context(
    monkeypatch, tmp_path
):
    """The prompt keeps its pinned verdict; a changed one is news exactly once."""
    _patch_platform(monkeypatch, "Linux")
    session = "containment-change-report"
    os_sandbox_module.forget_shell_containment_changes()
    policy = SandboxPolicy(enabled=True)

    # Turn 1: a binary outside the trusted dirs, so the prompt pins "unverified".
    untrusted = tmp_path / "bwrap"
    untrusted.write_text("")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: str(untrusted))
    assert (
        os_sandbox_module.resolve_session_containment_state(session, policy)
        == "unverified"
    )
    assert os_sandbox_module.shell_containment_change_line(session, policy) is None

    # The mechanism is gone: that is a change, and it is said once.
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)
    line = os_sandbox_module.shell_containment_change_line(session, policy)
    assert line is not None and line.startswith("- Sandbox:")
    assert os_sandbox_module.shell_containment_change_line(session, policy) is None

    # Back to the pinned verdict: nothing to say, and the next change is news again.
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: str(untrusted))
    assert os_sandbox_module.shell_containment_change_line(session, policy) is None
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)
    assert os_sandbox_module.shell_containment_change_line(session, policy) is not None


def test_an_uncontained_deny_fallback_is_reported_as_a_refusal(monkeypatch, tmp_path):
    """Under fallback=deny a shell call is refused, so the line must not say otherwise."""
    _patch_platform(monkeypatch, "Linux")
    session = "containment-deny-fallback"
    os_sandbox_module.forget_shell_containment_changes()
    untrusted = tmp_path / "bwrap"
    untrusted.write_text("")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: str(untrusted))
    deny = SandboxPolicy(enabled=True, fallback="deny")
    assert (
        os_sandbox_module.resolve_session_containment_state(session, deny)
        == "unverified"
    )

    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)
    line = os_sandbox_module.shell_containment_change_line(session, deny)

    assert line is not None
    assert "refused" in line
    assert "now run directly" not in line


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
