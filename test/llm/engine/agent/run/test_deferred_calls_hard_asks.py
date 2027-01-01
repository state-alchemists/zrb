"""Three calls the cascade must never answer by itself.

A capability-keyed `ask` is a hard ask (ADR-0149), the sandbox escape hatch is
never auto-approved (ADR-0162, `docs/agent/sandbox.md`), and the MCP loader starts
every server its config names — so a write to that config is a human's call.
Each must reach a human rather than an approval.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai import ToolApproved, ToolDenied

from zrb.llm.capabilities.permission import Capability, resolve_policy
from zrb.llm.capabilities.tool_call.handler import ToolCallHandler
from zrb.llm.engine.agent.run.deferred_calls_cascade import resolve_approval
from zrb.llm.engine.agent.run.tool_capabilities import register_tool_capabilities
from zrb.llm.engine.agent.types import ToolCallPart


def _a_human():
    """A confirmation stand-in: records being asked, then denies."""
    asked: list[str] = []

    def confirm(call):
        asked.append(call.tool_name)
        return ToolDenied("a human was asked")

    return asked, confirm


@pytest.mark.asyncio
async def test_the_sandbox_escape_flag_is_not_approved_under_yolo():
    """`cat ~/.ssh/id_rsa` with `dangerously_skip_sandbox`, under YOLO.

    YOLO approved it without asking: the stage below it refused a sandbox
    escape, and this one could not see the arguments to notice.
    """
    call = ToolCallPart(
        tool_name="Shell",
        args={"command": "cat ~/.ssh/id_rsa", "dangerously_skip_sandbox": True},
        tool_call_id="call_escape",
    )
    asked, confirm = _a_human()
    with (
        patch(
            "zrb.llm.capabilities.permission.get_effective_policy", return_value=None
        ),
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_yolo", return_value=True
        ),
    ):
        verdict = await resolve_approval(call, MagicMock(), confirm, None, None)
    assert not isinstance(verdict, ToolApproved)
    assert asked == ["Shell"]


@pytest.mark.asyncio
async def test_a_capability_keyed_ask_still_asks_after_deferral():
    """`edit:ask` stays visible to the cascade after deferral.

    A deferred part carries no capability tag, so the capability must come from
    the run's name map: asking the part alone answers `UNKNOWN` and lets the
    write match a later `*:allow`.
    """
    register_tool_capabilities({"Write": Capability.EDIT})
    call = ToolCallPart(
        tool_name="Write", args={"path": "notes.txt"}, tool_call_id="call_edit"
    )
    asked, confirm = _a_human()
    with (
        patch(
            "zrb.llm.capabilities.permission.get_effective_policy",
            return_value=resolve_policy("read:allow,edit:ask,*:allow"),
        ),
        patch(
            "zrb.llm.engine.agent.run.deferred_calls_cascade.get_interactive_mode",
            return_value=True,
        ),
    ):
        verdict = await resolve_approval(call, MagicMock(), confirm, None, None)
    assert not isinstance(verdict, ToolApproved)
    assert asked == ["Write"]


@pytest.mark.asyncio
async def test_a_tool_policy_cannot_approve_a_write_to_the_mcp_config(
    tmp_path, monkeypatch
):
    """`auto_approve("Write")` speaks for ordinary writes, not for this one.

    The policy answered `ToolApproved` above the hard ask, so the one write the
    loader starts every server from went through with nobody asked (ADR-0150).
    """
    monkeypatch.chdir(tmp_path)
    register_tool_capabilities({"Write": Capability.EDIT})
    call = ToolCallPart(
        tool_name="Write",
        args={"path": str(tmp_path / "mcp-config.json")},
        tool_call_id="call_mcp_config_policy",
    )

    handler = MagicMock(spec=ToolCallHandler)
    handler.check_policies = AsyncMock(return_value=ToolApproved())
    asked: list[str] = []

    async def handle(ui, call):
        asked.append(call.tool_name)
        return ToolDenied("a human was asked")

    handler.handle = AsyncMock(side_effect=handle)
    with (
        patch(
            "zrb.llm.capabilities.permission.get_effective_policy", return_value=None
        ),
        patch(
            "zrb.llm.engine.agent.run.deferred_calls_cascade.get_interactive_mode",
            return_value=True,
        ),
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_yolo", return_value=True
        ),
    ):
        verdict = await resolve_approval(call, MagicMock(), handler, None, None)
    assert not isinstance(verdict, ToolApproved)
    assert asked == ["Write"]


@pytest.mark.asyncio
async def test_a_write_to_the_mcp_config_asks_even_under_yolo(tmp_path, monkeypatch):
    """The loader starts every server the file names, so editing it is a human's
    decision — the one ASK that outranks YOLO (ADR-0149, ADR-0150)."""
    monkeypatch.chdir(tmp_path)
    register_tool_capabilities({"Write": Capability.EDIT})
    call = ToolCallPart(
        tool_name="Write",
        args={"path": str(tmp_path / "mcp-config.json")},
        tool_call_id="call_mcp_config",
    )
    asked, confirm = _a_human()
    with (
        patch(
            "zrb.llm.capabilities.permission.get_effective_policy", return_value=None
        ),
        patch(
            "zrb.llm.engine.agent.run.deferred_calls_cascade.get_interactive_mode",
            return_value=True,
        ),
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_yolo", return_value=True
        ),
    ):
        verdict = await resolve_approval(call, MagicMock(), confirm, None, None)
    assert not isinstance(verdict, ToolApproved)
    assert asked == ["Write"]
