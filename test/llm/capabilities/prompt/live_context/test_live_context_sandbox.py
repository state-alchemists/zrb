"""The live context states the sandbox status every turn, in every state.

The status is a probe result, so it is a per-turn fact: the system prompt no
longer carries it, and silence is not one of the states — in a per-turn block it
reads as no information rather than as safety.
"""

import pytest

from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.prompt.live_context.context import render_live_context
from zrb.llm.capabilities.sandbox import SandboxPolicy
from zrb.llm.capabilities.sandbox import os_sandbox as os_sandbox_module
from zrb.llm.capabilities.sandbox import sandbox_policy
from zrb.llm.capabilities.sandbox import status_line as status_line_module


def _ctx(session: str) -> Context:
    shared_ctx = SharedContext(input={"interactive": True, "session": session})
    return Context(shared_ctx, "test", 0, "")


def _render(policy: SandboxPolicy) -> str:
    with sandbox_policy(policy):
        return render_live_context(_ctx("sandbox-status"))


@pytest.mark.skipif(
    os_sandbox_module.platform.system() == "Windows",
    reason="no POSIX mechanism to state",
)
def test_a_contained_shell_is_stated_rather_than_left_silent(monkeypatch):
    monkeypatch.setattr(
        status_line_module, "shell_containment_state", lambda policy: "contained"
    )

    line = _render(SandboxPolicy(enabled=True))

    assert "files contained" in line
    assert "shell commands run inside the same boundary" in line


@pytest.mark.skipif(
    os_sandbox_module.platform.system() == "Windows",
    reason="no POSIX mechanism to state",
)
def test_an_unproven_wrap_is_stated_as_unproven(monkeypatch):
    monkeypatch.setattr(
        status_line_module, "shell_containment_state", lambda policy: "unverified"
    )

    line = _render(SandboxPolicy(enabled=True))

    assert "shell commands unproven" in line
    assert "treat a shell command as reaching it directly" in line


def test_a_deny_fallback_is_stated_as_a_refusal(monkeypatch):
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)

    line = _render(SandboxPolicy(enabled=True, fallback="deny"))

    assert "shell commands refused" in line
    assert "Shell runs commands directly" not in line


def test_an_uncontained_shell_is_stated_as_reaching_the_machine(monkeypatch):
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)

    line = _render(SandboxPolicy(enabled=True))

    assert "Shell runs commands directly on this machine" in line


def test_the_disabled_state_is_stated_too():
    line = _render(SandboxPolicy(enabled=False))

    assert "Sandbox: none" in line


def test_every_turn_states_it_again(monkeypatch):
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)
    policy = SandboxPolicy(enabled=True)

    with sandbox_policy(policy):
        first = render_live_context(_ctx("sandbox-status"))
        second = render_live_context(_ctx("sandbox-status"))

    assert "- Sandbox:" in first
    assert "- Sandbox:" in second
