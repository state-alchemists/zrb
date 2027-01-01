"""The loop-rotation cursor: where each scope's window of loops starts.

It lives in `.state/` keyed by the store rather than the conversation: a rotation
that restarted with every session would show the same first window forever, which
is the failure it exists to fix.
"""

from __future__ import annotations

from zrb.llm.capabilities.prompt.memory_context_state import (
    STATE_LOCK,
    is_valid_offset,
    parse_offset_map,
    read_json_object,
    write_json_atomic,
)
from zrb.llm.contracts.memory import paths, render
from zrb.llm.contracts.memory.model import GLOBAL_SCOPE, normalize_scope

_ROTATION_KEY = "loop-rotation"


def read_rotation_offset(scope: str = GLOBAL_SCOPE) -> int:
    """Where *scope*'s loop window starts, or ``0`` when nothing has rotated yet.

    A missing or nonsensical cursor reads as zero: the cost of being wrong is one
    repeated window, while raising would stop a turn over a truncated scratch file.
    """
    payload = _read_rotation_payload()
    normalized = normalize_scope(scope)
    if normalized == GLOBAL_SCOPE:
        return _offset_or_zero(payload.get("offset"))
    scopes = payload.get("scopes")
    if not isinstance(scopes, dict):
        return 0
    return _offset_or_zero(scopes.get(normalized))


def build_core_offsets(
    active_scope: str, global_offset: int, project_offset: int
) -> dict[str, int]:
    offsets = {GLOBAL_SCOPE: global_offset}
    if active_scope != GLOBAL_SCOPE:
        offsets[active_scope] = project_offset
    return offsets


def count_tier_loops(
    view: render.CoreView,
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Return ``((global_shown, global_total), (project_shown, project_total))``."""
    global_shown = _count_global(view.shown)
    global_hidden = _count_global(view.hidden)
    project_shown = len(view.shown) - global_shown
    project_hidden = len(view.hidden) - global_hidden
    return (
        (global_shown, global_shown + global_hidden),
        (project_shown, project_shown + project_hidden),
    )


def advance_rotation(
    global_counts: tuple[int, int],
    active_scope: str = GLOBAL_SCOPE,
    project_counts: tuple[int, int] = (0, 0),
) -> None:
    """Move global and active-scope cursors past the loops this block showed.

    Each tier is its own ring: an offset past its total wraps. A tier that showed
    nothing leaves its cursor alone.
    """
    global_shown, global_total = global_counts
    project_shown, project_total = project_counts
    scope = normalize_scope(active_scope)
    advance_global = global_shown > 0 and global_total > 0
    advance_project = scope != GLOBAL_SCOPE and project_shown > 0 and project_total > 0
    if not advance_global and not advance_project:
        return
    with STATE_LOCK:
        global_offset, scope_offsets = _read_rotation_state()
        if advance_global:
            global_offset = (global_offset + global_shown) % global_total
        if advance_project:
            scope_offsets[scope] = (
                scope_offsets.get(scope, 0) + project_shown
            ) % project_total
        _write_rotation_state(global_offset, scope_offsets)


def _count_global(facts) -> int:
    return sum(1 for fact in facts if normalize_scope(fact.scope) == GLOBAL_SCOPE)


def _read_rotation_payload() -> dict[str, object]:
    return read_json_object(paths.state_path(_ROTATION_KEY)) or {}


def _read_rotation_state() -> tuple[int, dict[str, int]]:
    payload = _read_rotation_payload()
    scope_offsets = parse_offset_map(payload.get("scopes")) or {}
    return _offset_or_zero(payload.get("offset")), scope_offsets


def _write_rotation_state(global_offset: int, scope_offsets: dict[str, int]) -> None:
    payload: dict[str, object] = {"offset": global_offset}
    if scope_offsets:
        payload["scopes"] = scope_offsets
    try:
        write_json_atomic(paths.state_path(_ROTATION_KEY), payload)
    except OSError:
        pass


def _offset_or_zero(raw: object) -> int:
    return raw if is_valid_offset(raw) else 0
