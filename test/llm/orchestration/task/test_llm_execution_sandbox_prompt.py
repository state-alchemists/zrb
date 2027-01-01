"""Tests that `execute_llm_task_turn` binds sandbox policy and UI before prompt rendering."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.prompt.system_context import system_context
from zrb.llm.capabilities.sandbox import (
    SandboxPolicy,
    create_sandboxed_argv,
    forget_sandbox_capability,
)
from zrb.llm.capabilities.sandbox import os_sandbox as os_sandbox_module
from zrb.llm.orchestration.task.llm_execution import (
    LLMExecutionConfig,
    execute_llm_task_turn,
)


def _make_config(*, sandbox=None, uis=None) -> LLMExecutionConfig:
    return LLMExecutionConfig(
        message="hello",
        attachment=None,
        summarize_commands=[],
        uis=list(uis or []),
        yolo=False,
        dynamic_yolo=None,
        permissions=None,
        sandbox=sandbox,
        llm_limiter=MagicMock(),
        tool_confirmation=None,
        hook_manager=None,
        approval_channel=None,
        stream_observers=[],
        history_processors=[],
        capabilities=[],
        model_getter=None,
        model_renderer=None,
    )


def _make_task(captured: dict[str, object]) -> MagicMock:
    task = MagicMock()
    task.get_conversation_name.return_value = "conv-1"
    hm = MagicMock()
    hm.load.return_value = []
    task.get_history_manager.return_value = hm

    def _get_system_prompt(ctx):
        prompt = system_context(ctx, "base", lambda _c, p: p)
        captured["system_prompt"] = prompt
        return prompt

    task.get_system_prompt.side_effect = _get_system_prompt
    task.get_live_context_async = AsyncMock(return_value="live")
    task.get_all_tools.return_value = []
    task.get_all_toolsets.return_value = []
    task.get_model.return_value = "openai:gpt-4o"
    task.get_model_settings.return_value = None
    task.structured_speech_reply_getter = None
    task.has_structured_speech_reply = False
    task.get_effective_prompt.return_value = ("hello", None)
    task.post_process_output.side_effect = lambda out: out
    return task


@pytest.mark.asyncio
async def test_execute_llm_task_turn_reflects_task_level_sandbox_false_in_system_prompt(
    monkeypatch,
):
    """`LLMTask(sandbox=False)` over `CFG.LLM_SANDBOX_ENABLED=True` renders `Sandbox: none`."""
    forget_sandbox_capability()
    monkeypatch.setattr(CFG, "LLM_SANDBOX_ENABLED", True)
    captured: dict[str, object] = {}
    task = _make_task(captured)
    ctx = MagicMock()
    ctx.render.side_effect = lambda x: x
    run_kwargs: dict[str, object] = {}

    async def _run_agent(**kwargs):
        run_kwargs.update(kwargs)
        return "ok", []

    await execute_llm_task_turn(
        task=task,
        ctx=ctx,
        config=_make_config(sandbox=False),
        toolsets=[],
        create_agent_fn=MagicMock(return_value=MagicMock()),
        run_agent_fn=_run_agent,
        summarize_history_fn=AsyncMock(),
    )

    assert "Sandbox: none" in str(captured["system_prompt"])
    assert isinstance(run_kwargs["sandbox_policy"], SandboxPolicy)
    assert run_kwargs["sandbox_policy"].enabled is False


@pytest.mark.asyncio
async def test_execute_llm_task_turn_reflects_task_level_sandbox_true_in_system_prompt(
    monkeypatch,
):
    """`LLMTask(sandbox=True)` over `CFG.LLM_SANDBOX_ENABLED=False` renders contained state."""
    forget_sandbox_capability()
    monkeypatch.setattr(CFG, "LLM_SANDBOX_ENABLED", False)
    monkeypatch.setattr(
        "zrb.llm.capabilities.prompt.system_context.shell_containment_state",
        lambda policy: "contained" if policy.enabled else "uncontained",
    )
    captured: dict[str, object] = {}
    task = _make_task(captured)
    ctx = MagicMock()
    ctx.render.side_effect = lambda x: x

    await execute_llm_task_turn(
        task=task,
        ctx=ctx,
        config=_make_config(sandbox=True),
        toolsets=[],
        create_agent_fn=MagicMock(return_value=MagicMock()),
        run_agent_fn=AsyncMock(return_value=("ok", [])),
        summarize_history_fn=AsyncMock(),
    )

    assert "- Sandbox:" not in str(captured["system_prompt"])


@pytest.mark.asyncio
async def test_execute_llm_task_turn_reflects_ui_sandbox_toggle_in_system_prompt(
    monkeypatch,
):
    """`/sandbox off` on the session UI renders `Sandbox: none` in the system prompt."""
    forget_sandbox_capability()
    monkeypatch.setattr(CFG, "LLM_SANDBOX_ENABLED", True)
    ui = MagicMock()
    ui.tools = SimpleNamespace(sandbox_override=False)
    captured: dict[str, object] = {}
    task = _make_task(captured)
    ctx = MagicMock()
    ctx.render.side_effect = lambda x: x

    await execute_llm_task_turn(
        task=task,
        ctx=ctx,
        config=_make_config(sandbox=None, uis=[ui]),
        toolsets=[],
        create_agent_fn=MagicMock(return_value=MagicMock()),
        run_agent_fn=AsyncMock(return_value=("ok", [])),
        summarize_history_fn=AsyncMock(),
    )

    assert "Sandbox: none" in str(captured["system_prompt"])


@pytest.mark.asyncio
async def test_turn_1_probes_trusted_system_binary_and_stays_byte_identical_on_turn_2(
    monkeypatch,
):
    """Trusted system binaries are probed on Turn 1 so Turn 1 and Turn 2 match byte-for-byte."""
    true_bin = "/usr/bin/true"
    if not os.path.isfile(true_bin):
        pytest.skip("/usr/bin/true not present")
    forget_sandbox_capability()
    monkeypatch.setattr(CFG, "LLM_SANDBOX_ENABLED", True)
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: "Linux")
    real_which = os_sandbox_module.shutil.which
    monkeypatch.setattr(
        os_sandbox_module.shutil,
        "which",
        lambda name, *a, **k: (
            true_bin if name == "bwrap" else real_which(name, *a, **k)
        ),
    )

    prompts: list[str] = []

    async def _run_turn():
        captured: dict[str, object] = {}
        task = _make_task(captured)
        task.get_conversation_name.return_value = "conv-trusted"
        ctx = MagicMock()
        ctx.render.side_effect = lambda x: x
        await execute_llm_task_turn(
            task=task,
            ctx=ctx,
            config=_make_config(sandbox=None),
            toolsets=[],
            create_agent_fn=MagicMock(return_value=MagicMock()),
            run_agent_fn=AsyncMock(return_value=("ok", [])),
            summarize_history_fn=AsyncMock(),
        )
        prompts.append(str(captured["system_prompt"]))

    try:
        # Turn 1 probes `/usr/bin/true` (exit 0) -> already "contained" on Turn 1.
        await _run_turn()
        assert "- Sandbox:" not in prompts[0]

        # Turn 2 emits the exact byte-identical system prompt.
        await _run_turn()
        assert prompts[1] == prompts[0]
    finally:
        forget_sandbox_capability()


@pytest.mark.asyncio
async def test_turn_1_and_turn_2_produce_byte_identical_system_prompt_after_shell_launch(
    monkeypatch, tmp_path
):
    """Even with an untrusted custom PATH binary, Turn 2 stays byte-identical to Turn 1."""
    forget_sandbox_capability()
    monkeypatch.setattr(CFG, "LLM_SANDBOX_ENABLED", True)
    monkeypatch.setattr(os_sandbox_module.platform, "system", lambda: "Linux")

    custom_bwrap = tmp_path / "bwrap"
    custom_bwrap.write_text("#!/bin/sh\nexit 0\n")
    custom_bwrap.chmod(0o755)
    real_which = os_sandbox_module.shutil.which
    monkeypatch.setattr(
        os_sandbox_module.shutil,
        "which",
        lambda name, *a, **k: (
            str(custom_bwrap) if name == "bwrap" else real_which(name, *a, **k)
        ),
    )

    prompts: list[str] = []

    async def _run_turn(conv_name: str, *, sandbox=None):
        captured: dict[str, object] = {}
        task = _make_task(captured)
        task.get_conversation_name.return_value = conv_name
        ctx = MagicMock()
        ctx.render.side_effect = lambda x: x
        await execute_llm_task_turn(
            task=task,
            ctx=ctx,
            config=_make_config(sandbox=sandbox),
            toolsets=[],
            create_agent_fn=MagicMock(return_value=MagicMock()),
            run_agent_fn=AsyncMock(return_value=("ok", [])),
            summarize_history_fn=AsyncMock(),
        )
        prompts.append(str(captured["system_prompt"]))

    try:
        await _run_turn("conv-cache-test")
        assert "files contained, shell commands unproven" in prompts[0]

        # Simulate a shell launch during Turn 1 proving custom_bwrap works.
        if os.name == "posix":
            create_sandboxed_argv(
                ["sh", "-c", "true"],
                SandboxPolicy(enabled=True, writable_paths=(str(tmp_path),)),
            )

        await _run_turn("conv-cache-test")
        assert prompts[1] == prompts[0]

        # A brand-new conversation picks up the already-verified contained state.
        if os.name == "posix":
            await _run_turn("conv-new-session")
            assert "- Sandbox:" not in prompts[2]

        # Explicitly disabling sandbox on the same conversation still updates the line.
        await _run_turn("conv-cache-test", sandbox=False)
        assert "Sandbox: none" in prompts[-1]
    finally:
        forget_sandbox_capability()
