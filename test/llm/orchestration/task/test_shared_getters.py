"""`resolve_skip_approval` wraps a task's own decision in the shared one."""

from zrb.llm.capabilities.permission import Capability
from zrb.llm.capabilities.tool.file import write_file
from zrb.llm.engine.agent.run.tool_capabilities import get_tool_capability
from zrb.llm.orchestration.task.shared_getters import resolve_skip_approval


def test_a_tasks_own_decision_is_wrapped_so_a_hard_ask_still_wins():
    """`dynamic_yolo` answers last: after the map is registered and a hard ask.

    A task that brings its own callback must register its map first, or the
    deferred cascade reads its tools as UNKNOWN and a later `*:allow` answers
    for an edit the user had gated (ADR-0146).
    """
    decision = resolve_skip_approval(None, False, [write_file], lambda *_: True)

    assert get_tool_capability("Write") is Capability.EDIT
    assert decision("Write", {"path": "notes.txt"}) is True
    assert decision("Write", {"path": "mcp-config.json"}) is False
