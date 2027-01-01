"""Live context reports a changed sandbox verdict under the key Turn 1 pinned it.

Turn 1 pins the verdict under the session's ownership key. In web chat that key
is the chat session ID, while the render is handed the display name, so a lookup
by name finds nothing and the change is never reported.
"""

import pytest

from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.prompt.live_context.context import render_live_context
from zrb.llm.capabilities.sandbox import SandboxPolicy
from zrb.llm.capabilities.sandbox import os_sandbox as os_sandbox_module
from zrb.llm.capabilities.sandbox import sandbox_policy
from zrb.llm.contracts.shared.ambient_state import (
    current_chat_session_id,
    get_session_ownership_key,
)


def _ctx(session: str) -> Context:
    shared_ctx = SharedContext(input={"interactive": True, "session": session})
    return Context(shared_ctx, "test", 0, "")


@pytest.mark.skipif(
    os_sandbox_module.platform.system() == "Windows",
    reason="no POSIX sandbox to pin",
)
def test_a_web_chat_hears_of_a_containment_change(monkeypatch, tmp_path):
    """Pinned under the chat session ID, reported while rendering by display name."""
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: "Linux")
    os_sandbox_module.forget_shell_containment_changes()
    untrusted = tmp_path / "bwrap"
    untrusted.write_text("")
    monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: str(untrusted))
    policy = SandboxPolicy(enabled=True)
    display_name = "My web chat"
    token = current_chat_session_id.set("web-chat-session-id")
    try:
        key = get_session_ownership_key(display_name)
        assert key != display_name
        assert (
            os_sandbox_module.resolve_session_containment_state(key, policy)
            == "unverified"
        )

        # The mechanism is gone before the next turn: that is news.
        monkeypatch.setattr(os_sandbox_module.shutil, "which", lambda name: None)
        with sandbox_policy(policy):
            text = render_live_context(_ctx(display_name))
    finally:
        current_chat_session_id.reset(token)

    assert "- Sandbox:" in text
