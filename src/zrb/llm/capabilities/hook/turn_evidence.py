"""LLM-free evidence gates over a turn's messages.

`runner.py` uses these to compute `wrote_files` and `changed_paths` for the
`STOP` hook payload, a hook uses `turn_states_preference` to decide which
turns carry a standing preference, and the finish-nudge gate uses
`turn_tool_names` to decide whether a turn did anything at all.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.engine.agent.types import ModelMessage

# Not imported from `llm.tool`, which transitively loads `pydantic_ai`.
FILE_MUTATING_TOOL_NAMES = frozenset({"Write", "Edit", "RM", "MV"})

# Precision over recall: a false positive costs only one cheap async judge call.
_PREFERENCE_SIGNAL_RE = re.compile(
    r"\b(i prefer|please remember|remember that|from now on|going forward|"
    r"always use|never use|as a rule)\b",
    re.IGNORECASE,
)


def turn_tool_names(turn_messages: Sequence["ModelMessage"]) -> list[str]:
    """Every tool name the turn called, in call order, repeats included."""
    from zrb.llm.engine.agent.types import (  # lazy: zrb internal (heavy via transitive)
        ModelResponse,
        ToolCallPart,
    )

    names: list[str] = []
    for msg in turn_messages:
        if not isinstance(msg, ModelResponse):
            continue
        for part in getattr(msg, "parts", []):
            if isinstance(part, ToolCallPart):
                names.append(part.tool_name)
    return names


def _has_call_to(
    turn_messages: Sequence["ModelMessage"], tool_names: frozenset[str]
) -> bool:
    """Whether *turn_messages* contains a call to any of *tool_names*."""
    return any(name in tool_names for name in turn_tool_names(turn_messages))


def turn_wrote_files(
    turn_messages: Sequence["ModelMessage"],
    tool_names: frozenset[str] = FILE_MUTATING_TOOL_NAMES,
) -> bool:
    """Whether *turn_messages* contains a call to a file-mutating tool."""
    return _has_call_to(turn_messages, tool_names)


# Argument names carrying a filesystem path on the mutating tools: `path` for
# Write/Edit/RM, `src`/`dst` for MV.
_PATH_ARG_NAMES = ("path", "src", "dst")


def turn_changed_paths(
    turn_messages: Sequence["ModelMessage"],
    tool_names: frozenset[str] = FILE_MUTATING_TOOL_NAMES,
) -> list[str]:
    """Paths named by file-mutating tool calls, deduplicated in first-seen order.

    Files changed through a shell command are not seen."""
    from zrb.llm.engine.agent.types import (  # lazy: zrb internal (heavy via transitive)
        ModelResponse,
        ToolCallPart,
    )

    seen: dict[str, None] = {}
    for msg in turn_messages:
        if not isinstance(msg, ModelResponse):
            continue
        for part in getattr(msg, "parts", []):
            if not isinstance(part, ToolCallPart) or part.tool_name not in tool_names:
                continue
            try:
                args = part.args_as_dict()
            except ValueError:
                continue
            for name in _PATH_ARG_NAMES:
                value = args.get(name)
                if isinstance(value, str) and value:
                    seen.setdefault(value, None)
    return list(seen)


def turn_states_preference(turn_messages: Sequence[object]) -> bool:
    """Whether a user prompt in *turn_messages* reads like a standing preference."""
    from zrb.llm.engine.agent.types import (  # lazy: zrb internal (heavy via transitive)
        ModelRequest,
        UserPromptPart,
    )

    for msg in turn_messages:
        if not isinstance(msg, ModelRequest):
            continue
        for part in getattr(msg, "parts", []):
            if not isinstance(part, UserPromptPart):
                continue
            content = part.content
            if isinstance(content, str) and _PREFERENCE_SIGNAL_RE.search(content):
                return True
    return False
