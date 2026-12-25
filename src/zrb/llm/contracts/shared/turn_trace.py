"""An opt-in trace of what a turn does behind the user's back.

A turn is more than the model's answer: the model name goes through a getter
chain, hooks fire unseen, a retry rewrites the history, a compaction replaces
it. Each of those already leaves a debug line somewhere; none leaves a record
that reads in order. With `LLM_TRACE_ENABLED` on, `trace_event` appends one
JSON line per such stage to `trace-YYYY-MM.jsonl`, in the directory and month
file convention of the usage and request logs (`usage_log.store_path`).

Every line carries `timestamp`, `session`, `turn` (the id the turn's request
rows carry, so the two logs join on it) and `stage`, then the stage's own
fields. Names, counts and durations only — never prompt text, tool arguments
or error messages. A call site is one `trace_event(...)` line; a field that
costs something to compute is behind `is_trace_enabled()`. Off, the whole
cost is one setting read.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from zrb.config.config import CFG
from zrb.llm.contracts.shared.agent_state import get_current_turn_id
from zrb.llm.contracts.shared.usage_log import (
    current_component,
    current_conversation_name,
    store_path,
)

_FILE_PREFIX = "trace-"


def is_trace_enabled() -> bool:
    """Whether trace lines are written."""
    return bool(CFG.LLM_TRACE_ENABLED)


def trace_event(stage: str, **fields: object) -> None:
    """Append one line for *stage* when the trace is on; do nothing otherwise.

    A trace that cannot be written is dropped, never raised: observing a turn
    must not be what fails it.
    """
    if not CFG.LLM_TRACE_ENABLED:
        return
    now = datetime.now(timezone.utc)
    line = {
        "timestamp": now.isoformat(),
        "session": current_conversation_name(),
        "turn": get_current_turn_id(),
        "component": current_component(),
        "stage": stage,
        **fields,
    }
    path = store_path(_FILE_PREFIX, now)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
    except (OSError, TypeError, ValueError):
        CFG.LOGGER.debug(f"Turn trace not written: {path}", exc_info=True)


def label_model(model: object) -> str:
    """A model as a trace line names it: the string, else the model's own name."""
    if isinstance(model, str):
        return model
    name = getattr(model, "model_name", None)
    return str(name) if name else type(model).__name__


def label_callable(function: object) -> str:
    """A hook or getter as a trace line names it: module and qualified name."""
    if function is None:
        return ""
    name = getattr(function, "__qualname__", None) or type(function).__name__
    return f"{getattr(function, '__module__', '')}.{name}".lstrip(".")
