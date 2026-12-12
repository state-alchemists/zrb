"""Build a live YOLO-mode inheritance checker for sub-agents."""

from __future__ import annotations

from collections.abc import Callable

from zrb.config.config import CFG
from zrb.llm.engine.agent.run.skip_approval import create_skip_approval_decision
from zrb.llm.engine.agent.run.tool_capabilities import get_tool_capability


def create_yolo_inheritance_checker() -> Callable[..., bool]:
    """Return a callable that reports whether this call skips approval.

    A sub-agent inherits the parent's permission rules and yolo state. The
    shared decision answers a hard ask and the policy first; the ambient yolo
    state answers only when neither did.
    """
    return create_skip_approval_decision(
        None, _should_yolo_skip_approval, capability_of=get_tool_capability
    )


def _should_yolo_skip_approval(
    tool_def: object = None, _args: dict | None = None
) -> bool:
    """Whether the ambient yolo state skips approval for *tool_def*."""
    # lazy: tests patch `zrb.llm.contracts.shared.agent_state.get_current_*` and
    # rely on the patch taking effect here. Hoisting would bind these names at
    # module-load and bypass the mocks.
    from zrb.llm.contracts.shared.agent_state import get_current_ui, get_current_yolo

    yolo_value = get_current_yolo()
    if isinstance(yolo_value, bool) and yolo_value:
        return True
    if isinstance(yolo_value, frozenset):
        if tool_def is None:
            return False
        tool_name = getattr(tool_def, "name", str(tool_def))
        return tool_name in yolo_value
    try:
        ui = get_current_ui()
        return bool(ui.tools.yolo) if ui is not None else False
    except Exception as e:
        CFG.LOGGER.debug(f"Could not read UI yolo state: {e}")
        return False
