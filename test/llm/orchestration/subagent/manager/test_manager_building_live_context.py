"""The block a sub-agent reads, rendered by the real live-context renderer.

`test_manager_building.py` replaces `render_live_context_without_memory` with a
literal, so its `system_context` test proves the wiring around a renderer and
never the block itself. These build the same definition and let the renderer run.
"""

import subprocess
from unittest.mock import patch

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.memory import remember
from zrb.llm.contracts.memory import paths
from zrb.llm.orchestration.subagent.manager.manager import (
    SubAgentDefinition,
    SubAgentManager,
)


@pytest.fixture(name="store_dir")
def memory_store(tmp_path, monkeypatch):
    """A store holding one pinned claim: the block a sub-agent must not receive."""
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 4_000, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()
    remember("staging-ssh-port", "Staging SSH is port 2222.", pin=True)
    return tmp_path / "memory"


def _git(repo, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _repo(tmp_path):
    """A committed repository, so the rendered state has something to show."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "T")
    (tmp_path / "a.txt").write_text("a")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "alpha-commit")
    return tmp_path


def _stateful_sub_agent_prompt() -> str:
    """The prompt a `system_context` sub-agent is built with, real renderer and all."""
    manager = SubAgentManager()
    manager.add_agent(
        SubAgentDefinition(
            name="stateful",
            path=".",
            description="d",
            system_prompt="Body.",
            inherit_sections=["principle", "system_context"],
        )
    )

    with patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create:
        manager.create_agent("stateful")
        return mock_create.call_args.kwargs["system_prompt"]


def _live_context_block(prompt: str) -> str:
    """The block the renderer built, cut out of the prompt around it.

    Not found by counting tags: the inherited principle carries the live-context
    anchor, whose prose names `<live-context>` too. The renderer's own block is
    the one that opens on a line of its own.
    """
    _, after_open = prompt.split("\n<live-context>\n", 1)
    block, _ = after_open.split("\n</live-context>", 1)
    return block


def test_a_sub_agent_live_context_is_the_one_the_renderer_builds(
    store_dir, tmp_path, monkeypatch
):
    """The block a delegate reads comes from the renderer, not from a stub.

    The renderer runs here — against a real `Context` (the build's own default),
    a real repository, and a store holding a pinned claim — and the block is
    read out of the prompt a delegate is actually built with.
    """
    monkeypatch.chdir(_repo(tmp_path))

    prompt = _stateful_sub_agent_prompt()
    block = _live_context_block(prompt)

    assert block.startswith("- Time: ")
    assert "- Git: " in block
    assert "Staging SSH is port 2222." not in block
    assert "<memory>" not in block


def test_a_sub_agent_live_context_arrives_without_a_git_directory(
    store_dir, tmp_path, monkeypatch
):
    """A delegate outside any repository still reads a state block.

    Runtime state is not git state: there is no git line to render there, and an
    empty render is dropped whole by the build. `- Time:` is what keeps the block
    non-empty, so it is the line this proves.
    """
    monkeypatch.chdir(tmp_path)

    prompt = _stateful_sub_agent_prompt()
    block = _live_context_block(prompt)

    assert block.startswith("- Time: ")
    assert "- Git: " not in block
    assert "Staging SSH is port 2222." not in block


def test_render_live_context_without_memory_respects_cwd_and_preserves_parent_state(
    tmp_path, monkeypatch
):
    """Sub-agent live context honors explicit `cwd` and never clobbers parent ContextVars."""
    from zrb.context.context import Context
    from zrb.context.shared_context import SharedContext
    from zrb.llm.capabilities.prompt.live_context.context import (
        render_live_context_without_memory,
    )
    from zrb.llm.contracts.shared.ambient_state import (
        get_current_tool_session,
        get_interactive_mode,
        set_current_tool_session,
        set_interactive_mode,
    )

    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    repo_dir = _repo(repo_path)
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    monkeypatch.chdir(plain_dir)

    prev_session = get_current_tool_session()
    prev_interactive = get_interactive_mode()
    set_current_tool_session("parent-session")
    set_interactive_mode(False)
    try:
        sub_ctx = Context(
            SharedContext(input={"session": "sub-session", "interactive": True}),
            "sub",
            0,
            "",
        )
        block = render_live_context_without_memory(sub_ctx, cwd=str(repo_dir))
        assert "- Git: " in block
        assert get_current_tool_session() == "parent-session"
        assert get_interactive_mode() is False
    finally:
        set_current_tool_session(prev_session)
        set_interactive_mode(prev_interactive)
