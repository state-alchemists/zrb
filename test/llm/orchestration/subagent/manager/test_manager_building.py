import logging
from unittest.mock import MagicMock, patch

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.memory import remember
from zrb.llm.contracts.memory import paths
from zrb.llm.orchestration.common_tools import apply_common_tools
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


def test_sub_agent_manager_add_toolset_factory():
    manager = SubAgentManager()
    ts = MagicMock()
    factory = MagicMock(return_value=ts)
    manager.append_toolset_factory(factory)

    agent_def = SubAgentDefinition("test", ".", "d", "p")
    manager.add_agent(agent_def)

    with patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create:
        manager.create_agent("test")
        resolved_ts = mock_create.call_args.kwargs["toolsets"]
        assert ts in resolved_ts
        factory.assert_called_once()


def test_sub_agent_definition_defaults_inherit_sections_none():
    """SubAgentDefinition without inherit_sections keeps its own prompt only
    (no parent persona/workflow injected)."""
    agent_def = SubAgentDefinition(
        name="standalone",
        path=".",
        description="d",
        system_prompt="You are a standalone agent.",
    )
    assert agent_def.inherit_sections is None


def test_sub_agent_manager_without_inherit_sections_skips_inheritance():
    """Agents with inherit_sections=None get only body + own guidance —
    no # Persona / # Workflow from the main agent."""
    manager = SubAgentManager()
    agent_def = SubAgentDefinition(
        name="standalone",
        path=".",
        description="d",
        system_prompt="You are a standalone agent. Do X.",
    )
    manager.add_agent(agent_def)

    with patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create:
        manager.create_agent("standalone")
        prompt = mock_create.call_args.kwargs["system_prompt"]
    assert "You are a standalone agent. Do X." in prompt
    assert "# Persona" not in prompt
    assert "# Workflow" not in prompt


def test_sub_agent_manager_inherit_sections_composes_parent_sections():
    """inherit_sections=[persona, workflow] prepends those rendered sections
    above the agent body."""
    manager = SubAgentManager()
    agent_def = SubAgentDefinition(
        name="inheriting",
        path=".",
        description="d",
        system_prompt="You are an inheriting agent.",
        inherit_sections=["persona", "workflow"],
    )
    manager.add_agent(agent_def)

    with patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create:
        manager.create_agent("inheriting")
        prompt = mock_create.call_args.kwargs["system_prompt"]

    persona_idx = prompt.find("# Persona")
    workflow_idx = prompt.find("# Workflow")
    body_idx = prompt.find("You are an inheriting agent.")
    assert persona_idx != -1
    assert workflow_idx != -1
    assert body_idx != -1
    # Inherited sections appear above the agent body.
    assert persona_idx < body_idx
    assert workflow_idx < body_idx


def test_a_sub_agent_prompt_carries_no_memory_block(store_dir):
    """The store is one agent's private record, so it does not travel.

    A delegate may run a different model or a different provider, and a reader
    handed the parent's pinned verdicts is not a second opinion. Two reasons,
    one rule: the sub-agent asks for a claim by name through `SearchMemory` when
    its definition allows that tool.
    """
    manager = SubAgentManager()
    agent_def = SubAgentDefinition(
        name="reviewer",
        path=".",
        description="d",
        system_prompt="Body.",
        inherit_sections=["principle"],
    )
    manager.add_agent(agent_def)

    with patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create:
        manager.create_agent("reviewer")
        prompt = mock_create.call_args.kwargs["system_prompt"]
    assert "Staging SSH is port 2222." not in prompt
    assert "<memory>" not in prompt
    assert "Body." in prompt


def test_a_sub_agent_with_system_context_gets_state_but_no_memory(store_dir):
    """`system_context` asks for runtime state, which is not the store.

    The block is not folded into the live context either: a definition that
    inherited `system_context` still reads a prompt with no claim in it.
    """
    manager = SubAgentManager()
    agent_def = SubAgentDefinition(
        name="stateful",
        path=".",
        description="d",
        system_prompt="Body.",
        inherit_sections=["principle", "system_context"],
    )
    manager.add_agent(agent_def)

    with (
        patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create,
        patch(
            "zrb.llm.capabilities.prompt.manager.render_live_context_without_memory",
            return_value="<live-context>state</live-context>",
        ),
    ):
        manager.create_agent("stateful")
        prompt = mock_create.call_args.kwargs["system_prompt"]
    assert "<live-context>state</live-context>" in prompt
    assert "Staging SSH is port 2222." not in prompt
    assert "<memory>" not in prompt


def test_a_failed_prompt_composition_is_reported_and_the_body_survives(caplog):
    """An inheritance failure costs the inherited sections, not the run.

    It must also be *visible*: the warning goes to the log through the root
    logger, and the same line goes to the chat window through `zrb_print`, as
    the LSP start notice does. A delegate that lost its parent's principle reads
    exactly like one that kept it, so silence is the one outcome nobody notices.
    """
    manager = SubAgentManager()
    manager.add_agent(
        SubAgentDefinition(
            name="reviewer",
            path=".",
            description="d",
            system_prompt="Body.",
            inherit_sections=["principle"],
        )
    )

    with (
        patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create,
        patch("zrb.llm.orchestration.subagent.building.zrb_print") as mock_print,
        patch(
            "zrb.llm.capabilities.prompt.manager.PromptManager.compose_prompt",
            side_effect=RuntimeError("prompt exploded"),
        ),
        caplog.at_level("WARNING"),
    ):
        manager.create_agent("reviewer")

    assert mock_create.call_args.kwargs["system_prompt"] == "Body."
    console_line = mock_print.call_args.args[0]
    assert "reviewer" in console_line
    assert "could not inherit principle" in console_line
    assert mock_print.call_args.kwargs["plain"] is True
    assert "could not inherit principle" in caplog.text
    assert logging.WARNING in {record.levelno for record in caplog.records}


def test_a_failed_live_context_is_reported_and_the_inherited_prompt_survives(
    caplog,
):
    """A live-context failure costs the state block only.

    The two steps are separate on purpose: a `system_context` render that raises
    leaves the sections already composed in place, and says so on both channels.
    """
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

    with (
        patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create,
        patch("zrb.llm.orchestration.subagent.building.zrb_print") as mock_print,
        patch(
            "zrb.llm.capabilities.prompt.manager.PromptManager.compose_prompt",
            return_value=lambda ctx: "INHERITED PRINCIPLE",
        ),
        patch(
            "zrb.llm.capabilities.prompt.manager.render_live_context_without_memory",
            side_effect=RuntimeError("no ambient state"),
        ),
        caplog.at_level("WARNING"),
    ):
        manager.create_agent("stateful")

    prompt = mock_create.call_args.kwargs["system_prompt"]
    assert "INHERITED PRINCIPLE" in prompt
    assert "Body." in prompt
    assert "<live-context>" not in prompt
    assert "could not inherit system_context" in mock_print.call_args.args[0]
    assert "could not inherit system_context" in caplog.text


def test_sub_agent_manager_inherit_sections_empty_list_means_opt_out():
    """inherit_sections=[] explicitly opts out (same observable result as
    None, but documents intent in the agent file)."""
    manager = SubAgentManager()
    agent_def = SubAgentDefinition(
        name="optout",
        path=".",
        description="d",
        system_prompt="Body only.",
        inherit_sections=[],
    )
    manager.add_agent(agent_def)

    with patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create:
        manager.create_agent("optout")
        prompt = mock_create.call_args.kwargs["system_prompt"]
    assert "# Persona" not in prompt
    assert "Body only." in prompt


def test_create_llm_chat_task_returns_none_for_unknown_agent():
    manager = SubAgentManager()
    assert manager.create_llm_chat_task("nope") is None


def test_create_agent_reports_a_failed_factory_only_definition():
    """A Python `get_agent` factory is that definition's only source: its
    system_prompt/tools are empty. Falling through `create_agent` would hide a
    transient factory failure behind a confident, promptless agent, so the
    failure is reported instead."""
    manager = SubAgentManager()
    factory = MagicMock(side_effect=RuntimeError("model provider unavailable"))
    manager.add_agent(
        SubAgentDefinition(
            name="factory-only",
            path=".",
            description="d",
            system_prompt="",
            agent_factory=factory,
        )
    )

    with patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create:
        with pytest.raises(RuntimeError, match="factory failed"):
            manager.create_agent("factory-only")

    factory.assert_called_once()
    mock_create.assert_not_called()


def test_create_agent_falls_back_to_the_markdown_prompt_when_factory_fails():
    """A definition that also carries a markdown prompt/tools keeps them as the
    fallback when its factory (an override) fails."""
    manager = SubAgentManager()
    factory = MagicMock(side_effect=RuntimeError("boom"))
    manager.add_agent(
        SubAgentDefinition(
            name="factory-with-prompt",
            path=".",
            description="d",
            system_prompt="You are the markdown fallback.",
            agent_factory=factory,
        )
    )

    with patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create:
        manager.create_agent("factory-with-prompt")

    prompt = mock_create.call_args.kwargs["system_prompt"]
    assert "You are the markdown fallback." in prompt


def test_create_agent_falls_back_to_tools_after_a_factory_failure():
    """An empty prompt is not "no fallback": declared tools and inherited
    sections still build a usable agent when the factory raises.

    A Python `get_agent` definition often has no prompt of its own while still
    naming the tools or sections its factory-free build needs.
    """
    manager = SubAgentManager()
    apply_common_tools(manager)
    factory = MagicMock(side_effect=RuntimeError("boom"))
    manager.add_agent(
        SubAgentDefinition(
            name="factory-with-tools",
            path=".",
            description="d",
            system_prompt="",
            tools=["Read"],
            inherit_sections=["system_context"],
            agent_factory=factory,
        )
    )

    with patch("zrb.llm.orchestration.subagent.building.create_agent") as mock_create:
        manager.create_agent("factory-with-tools")

    factory.assert_called_once()
    resolved_tools = mock_create.call_args.kwargs["tools"]
    names = {
        getattr(tool, "name", getattr(tool, "__name__", "")) for tool in resolved_tools
    }
    assert "Read" in names


def test_create_llm_chat_task_returns_none_for_agent_instance_definition():
    """A pre-built pydantic-ai Agent has no system_prompt/tools/model triple
    to re-derive a task's config from."""
    manager = SubAgentManager()
    mock_agent = MagicMock()
    manager.add_agent(
        SubAgentDefinition(
            name="inst-agent",
            path=".",
            description="d",
            system_prompt="p",
            agent_instance=mock_agent,
        )
    )
    assert manager.create_llm_chat_task("inst-agent") is None


def test_create_llm_chat_task_returns_none_for_agent_factory_definition():
    manager = SubAgentManager()
    manager.add_agent(
        SubAgentDefinition(
            name="fact-agent",
            path=".",
            description="d",
            system_prompt="p",
            agent_factory=lambda: MagicMock(),
        )
    )
    assert manager.create_llm_chat_task("fact-agent") is None


def test_create_llm_chat_task_builds_task_from_resolved_persona():
    """The resolved system prompt / tools / model — the same resolution
    `create_agent` uses — must reach the constructed LLMChatTask, so resuming
    a delegated session talks to the actual sub-agent, not the main agent.

    Uses a name that doesn't collide with any real *.agent.md on disk —
    `get_agent_definition` triggers a real filesystem scan on first call
    (`_ensure_loaded`), which would otherwise clobber a manually `add_agent`'d
    stub sharing a name with a built-in agent (e.g. "researcher")."""
    manager = SubAgentManager()

    def stub_researcher_tool():
        """A stub-researcher-only tool."""
        return "ok"

    def delegate_tool():
        """A delegate tool, must never reach a sub-agent."""
        return "nested"

    delegate_tool.zrb_is_delegate_tool = True
    manager.append_tool(stub_researcher_tool, delegate_tool)
    manager.add_agent(
        SubAgentDefinition(
            name="stub-researcher",
            path=".",
            description="Research agent",
            system_prompt="You are a stub researcher.",
            tools=["stub_researcher_tool", "delegate_tool"],
            model="test-model",
        )
    )

    mock_task = MagicMock()
    with (
        patch(
            "zrb.llm.orchestration.subagent.building.create_resumed_chat_task",
            return_value=mock_task,
        ) as create_resumed_chat_task,
        patch(
            "zrb.llm.orchestration.subagent.building.resolve_configured_model",
            return_value="resolved-test-model",
        ),
    ):
        result = manager.create_llm_chat_task("stub-researcher")

    assert result is mock_task
    create_resumed_chat_task.assert_called_once()
    build, name, description = create_resumed_chat_task.call_args.args
    assert "You are a stub researcher." in build.system_prompt
    assert stub_researcher_tool in build.tools
    assert delegate_tool not in build.tools
    assert build.model == "resolved-test-model"
    assert (name, description) == ("stub-researcher", "Research agent")


def test_common_tools_are_name_gated_for_sub_agents():
    manager = SubAgentManager()
    apply_common_tools(manager)
    manager.add_agent(
        SubAgentDefinition(
            name="read-only",
            path=".",
            description="Read-only agent",
            system_prompt="Read files only.",
            tools=["Read"],
        )
    )

    with patch(
        "zrb.llm.orchestration.subagent.building.create_agent"
    ) as mock_create_agent:
        manager.create_agent("read-only")
        resolved_tools = mock_create_agent.call_args.kwargs["tools"]

    names = {
        getattr(tool, "name", getattr(tool, "__name__", "")) for tool in resolved_tools
    }
    assert "Read" in names
    assert "Write" not in names
    assert "Shell" not in names


def test_a_sub_agent_registers_the_capabilities_of_the_tools_it_is_built_with():
    """The inheritance checker reads the ambient map by name, and the cascade
    reads it again once a call is deferred.

    A sub-agent built through this path must register the capabilities of the
    tools it is built with. Unregistered, its tool is looked up as UNKNOWN: an
    `edit:ask` rule misses it and a later `*:allow` answers — a write the user
    had gated runs unprompted.
    """
    from zrb.llm.capabilities.permission import Capability
    from zrb.llm.capabilities.tool.file import write_file
    from zrb.llm.engine.agent.run.tool_capabilities import (
        get_tool_capability,
        register_tool_capabilities,
    )

    # A map left by an earlier run, so "registered" is proved to mean "replaced
    # by this build" rather than "still the one from whatever ran before".
    register_tool_capabilities({"StaleTool": Capability.EDIT})

    manager = SubAgentManager()
    manager.append_tool(write_file)
    manager.add_agent(
        SubAgentDefinition(
            name="editor",
            path=".",
            description="Edits files.",
            system_prompt="Edit files.",
            tools=["Write"],
        )
    )

    with patch("zrb.llm.orchestration.subagent.building.create_agent"):
        manager.create_agent("editor")

    assert get_tool_capability("Write") is Capability.EDIT
    assert get_tool_capability("StaleTool") is Capability.UNKNOWN
