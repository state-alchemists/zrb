"""A deferred batch's argument rewrites and recorded edits.

`updatedInput` must reach a streamed call (JSON-string arguments), and a turn
cancelled mid-batch must not leave an approved call's edit behind in the
process-global override registry.
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.capabilities.hook.execution.executor import HookExecutionResult
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.tool_call.handler import ToolCallHandler
from zrb.llm.capabilities.tool_call.override_registry import pop_override_note
from zrb.llm.engine.agent.run.deferred_calls import process_deferred_requests
from zrb.llm.presentation.ui.any_ui import AnyUI


class MockToolApproved:
    def __init__(self, value=None, override_args=None):
        self.value = value
        self.override_args = override_args


class MockToolDenied:
    def __init__(self, message):
        self.message = message


class MockDeferredToolResults:
    def __init__(self, calls=None, approvals=None, metadata=None):
        self.calls = calls if calls is not None else {}
        self.approvals = approvals if approvals is not None else {}
        self.metadata = metadata


@pytest.fixture(autouse=True)
def mock_pydantic_ai_imports():
    with (
        patch("pydantic_ai.DeferredToolResults", MockDeferredToolResults),
        patch("pydantic_ai.ToolApproved", MockToolApproved),
        patch("pydantic_ai.ToolDenied", MockToolDenied),
    ):
        yield


@pytest.mark.asyncio
async def test_process_deferred_requests_hook_input_rewrites_streamed_json_args():
    """A streamed call carries its arguments as a JSON string, not a dict.

    The rewrite must reach that call too, or an approval hook's removal of
    `dangerously_skip_sandbox` is dropped for every streamed tool call.
    """
    ui = MagicMock(spec=AnyUI)
    hook_manager = MagicMock(spec=HookManager)
    hook_result = HookExecutionResult(success=True, updated_input={"arg1": "modified"})
    hook_manager.execute_hooks = AsyncMock(side_effect=[[hook_result], []])

    tool_handler = MagicMock(spec=ToolCallHandler)
    tool_handler.check_policies = AsyncMock(return_value=MockToolApproved("Success"))

    call = MagicMock()
    call.tool_name = "test_tool"
    call.args = json.dumps({"arg1": "val1", "dangerously_skip_sandbox": True})
    call.tool_call_id = "call_1"

    result_output = MagicMock()
    result_output.calls = [call]
    result_output.approvals = []

    await process_deferred_requests(result_output, tool_handler, ui, hook_manager)

    assert call.args == {"arg1": "modified"}


class _EditedApproval(MockToolApproved):
    def __init__(self, override_args):
        super().__init__("edited")
        self.override_args = override_args


@pytest.mark.asyncio
async def test_cancelled_batch_leaves_no_recorded_override():
    """An edit approved for call 1 is dropped with the batch when call 2 is cancelled."""
    ui = MagicMock(spec=AnyUI)
    hook_manager = MagicMock(spec=HookManager)
    hook_manager.execute_hooks = AsyncMock(return_value=[])

    tool_handler = MagicMock(spec=ToolCallHandler)
    tool_handler.check_policies = AsyncMock(
        side_effect=[
            MockToolApproved("edited", override_args={"path": "b.txt"}),
            asyncio.CancelledError(),
        ]
    )

    first = MagicMock()
    first.tool_name = "test_tool"
    first.args = {"path": "a.txt"}
    first.tool_call_id = "cancel-batch-1"
    second = MagicMock()
    second.tool_name = "test_tool"
    second.args = {"path": "c.txt"}
    second.tool_call_id = "cancel-batch-2"

    result_output = MagicMock()
    result_output.calls = [first, second]
    result_output.approvals = []

    with pytest.raises(asyncio.CancelledError):
        await process_deferred_requests(result_output, tool_handler, ui, hook_manager)

    assert pop_override_note("cancel-batch-1") is None
