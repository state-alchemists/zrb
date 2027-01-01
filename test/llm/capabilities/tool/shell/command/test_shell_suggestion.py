"""Tests for shell failure suggestions, including macOS Seatbelt adjustments."""

from __future__ import annotations

from zrb.llm.capabilities.tool.shell.command import suggestion as suggestion_mod
from zrb.llm.capabilities.tool.shell.command.suggestion import suggest_next_step


def _patch_seatbelt(monkeypatch, *, darwin: bool, state: str) -> None:
    monkeypatch.setattr(
        suggestion_mod.platform, "system", lambda: "Darwin" if darwin else "Linux"
    )
    monkeypatch.setattr(suggestion_mod, "shell_containment_state", lambda policy: state)


def test_macos_seatbelt_avoids_sudo_and_ps_aux_suggestions(monkeypatch):
    """Setuid binaries (`sudo`, `/bin/ps`) fail under Seatbelt; suggest alternatives."""
    _patch_seatbelt(monkeypatch, darwin=True, state="contained")

    perm = suggest_next_step(
        "touch /etc/x", "", "Permission denied", False, 10, False, 17
    )
    assert "cannot run" in perm
    assert "Reaching for sudo" not in perm

    conn = suggest_next_step(
        "curl localhost:8080", "", "Connection refused", False, 10, False, 18
    )
    assert "pgrep -fl <service>" in conn
    assert "ps aux" not in conn

    timeout = suggest_next_step("sleep 5", "", "", True, 5, False, 0)
    assert "pgrep -fl <name>" in timeout
    assert "ps aux" not in timeout


def test_non_seatbelt_keeps_standard_suggestions(monkeypatch):
    """Linux and uncontained macOS keep standard `ps aux` and `sudo` wording."""
    for darwin, state in ((False, "contained"), (True, "uncontained")):
        _patch_seatbelt(monkeypatch, darwin=darwin, state=state)

        perm = suggest_next_step(
            "touch /etc/x", "", "Permission denied", False, 10, False, 17
        )
        assert "Reaching for sudo" in perm

        conn = suggest_next_step(
            "curl localhost:8080", "", "Connection refused", False, 10, False, 18
        )
        assert "ps aux | grep <service>" in conn

        timeout = suggest_next_step("sleep 5", "", "", True, 5, False, 0)
        assert "ps aux | grep <name>" in timeout
