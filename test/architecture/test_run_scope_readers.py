"""A run's state is read through `RunScope`, never from its per-field variable.

ADR-0004 moves what an agent run carries into one frozen `RunScope`. Step one
bound it beside the per-field `ContextVar`s; step two moved every reader to the
typed getters (`get_current_ui`, `get_current_turn_id`, ...), which read the
scope first and fall back to the variable outside a run. The variables remain
only as that fallback, written beside the scope until step three removes them.

A direct `.get()` on one of them bypasses the scope: inside a run that has
narrowed it (a hook hidden from the UI, a continuation under captured
authority) it answers with a stale value. This walks `src/zrb` for such a read.

**When this test fails** you called `.get()` on a per-field variable. Use the
getter in `zrb.llm.contracts.shared.agent_state` instead. If the field has no
getter, add one there (scope-first, with the variable as fallback), as
`get_current_turn_id` was. A writer that rebinds the variable must rebind the
scope too, with `override_run_scope(...)`.

`pending_turn_id`, `current_hook_state_observer` and `current_answer_presenter`
are not `RunScope` fields and may be read directly.
"""

import ast

from contextvar_scan import SRC, parse, relative

# The getters live beside the variables, and are the only readers allowed.
HOME = "llm/contracts/shared/agent_state.py"

PER_FIELD_VARS = frozenset(
    {
        "current_ui",
        "current_tool_confirmation",
        "current_yolo",
        "current_approval_channel",
        "current_hook_manager",
        "current_llm_limiter",
        "current_model",
        "current_small_model",
        "current_multimodal_model",
        "current_agent_run_scope",
        "current_nested_run",
        "current_turn_id",
    }
)


def _is_direct_read(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and (
            (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id in PER_FIELD_VARS
            )
            or (
                isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr in PER_FIELD_VARS
            )
        )
    )


def _direct_reads() -> list[str]:
    found: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        if relative(path) == HOME:
            continue
        for node in ast.walk(parse(path)):
            if _is_direct_read(node):
                found.append(f"{relative(path)}:{node.lineno}")
    return found


def test_no_reader_calls_get_on_a_per_field_run_variable():
    assert _direct_reads() == [], (
        "read a run's state through the typed getters in "
        f"{HOME}, not `.get()` on its per-field variable"
    )


def test_the_ratchet_sees_a_direct_read():
    tree = ast.parse("x = state.current_turn_id.get()\ny = current_ui.get()")
    assert sum(_is_direct_read(node) for node in ast.walk(tree)) == 2
    tree = ast.parse("x = pending_turn_id.get()\ny = get_current_ui()")
    assert not any(_is_direct_read(node) for node in ast.walk(tree))
