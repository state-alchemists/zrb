"""Tests for tool lifecycle hooks in ``zrb.llm.engine.agent.tool_hooks``."""

from unittest.mock import AsyncMock, patch

import pytest

from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.engine.agent.tool_hooks import fire_post_tool_use_failure


@pytest.mark.asyncio
async def test_post_tool_use_failure_passes_error_field():
    """PostToolUseFailure populates ``context.error`` so command/Python hooks see it."""
    mock_execute = AsyncMock(return_value=[])
    with patch(
        "zrb.llm.capabilities.hook.manager.manager.hook_manager.execute_hooks",
        mock_execute,
    ):
        await fire_post_tool_use_failure(
            "Shell", {"cmd": "false"}, RuntimeError("boom")
        )

    mock_execute.assert_awaited_once()
    args, kwargs = mock_execute.call_args
    assert args[0] == HookEvent.POST_TOOL_USE_FAILURE
    assert kwargs["tool_name"] == "Shell"
    assert kwargs["tool_input"] == {"cmd": "false"}
    assert kwargs["error"] == "boom"
