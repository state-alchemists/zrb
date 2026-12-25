"""`RunScope` is the only carrier of a run's state; its per-field variables are gone.

ADR-0004 moved what an agent run carries into one frozen `RunScope`. Step one
bound it beside the per-field `ContextVar`s, step two moved every reader to the
typed getters, and step three removed the variables. What is left is the scope
(`current_run_scope`), the getters (`get_current_ui`, `get_current_turn_id`, ...)
and `override_run_scope`, the one way to change what the getters answer.

A per-field variable brought back would carry a second copy of a run's state that
the scope does not know about: a hook run narrowed to hide the UI, or a
continuation under captured authority, would update one and not the other. This
walks `src/zrb` for any definition, import, attribute or exported name that
revives one.

**When this test fails** you named a removed variable. Read the field through its
getter in `zrb.llm.contracts.shared.agent_state`; to change it for a block, use
`override_run_scope(field=value)`, which also works outside a run. If the field
has no getter, add one there, reading the scope.

`pending_turn_id`, `current_hook_state_observer` and `current_answer_presenter`
are not `RunScope` fields and stay variables.
"""

import ast

from contextvar_scan import SRC, definitions, parse, relative

REMOVED_VARS = frozenset(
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


def _mentions(node: ast.AST) -> str | None:
    """The removed name `node` refers to, if it does."""
    if isinstance(node, ast.Name) and node.id in REMOVED_VARS:
        return node.id
    if isinstance(node, ast.Attribute) and node.attr in REMOVED_VARS:
        return node.attr
    if isinstance(node, ast.alias) and node.name in REMOVED_VARS:
        return node.name
    if isinstance(node, ast.Constant) and node.value in REMOVED_VARS:
        return node.value  # a name listed in an `__all__`
    return None


def _revivals() -> list[str]:
    found: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(parse(path)):
            name = _mentions(node)
            if name is not None:
                found.append(f"{relative(path)}:{getattr(node, 'lineno', 0)} {name}")
    return found


def test_no_module_refers_to_a_removed_per_field_variable():
    assert _revivals() == [], (
        "a run's state lives in `RunScope`; read it through the getters in "
        "llm/contracts/shared/agent_state.py and change it with `override_run_scope`"
    )


def test_no_context_var_is_defined_for_a_scope_field():
    defined = {name for _, name in definitions()}
    assert defined & REMOVED_VARS == set()


def test_the_registry_and_its_source_do_not_export_a_removed_variable():
    from zrb import contextvars as index
    from zrb.llm.contracts.shared import agent_state

    for module in (index, agent_state):
        assert REMOVED_VARS & set(module.__all__) == set(), module.__name__
        assert [n for n in REMOVED_VARS if hasattr(module, n)] == [], module.__name__


def test_every_scope_field_is_read_through_a_getter():
    """A field without a getter would be read by `.get()` on a variable, or not."""
    from dataclasses import fields

    from zrb.llm.contracts.shared import agent_state

    readers = {
        "ui": "get_current_ui",
        "tool_confirmation": "get_current_tool_confirmation",
        "yolo": "get_current_yolo",
        "approval_channel": "get_current_approval_channel",
        "hook_manager": "get_current_hook_manager",
        "limiter": "get_current_llm_limiter",
        "model": "get_current_model",
        "small_model": "get_current_small_model",
        "multimodal_model": "get_current_multimodal_model",
        "run_id": "get_current_agent_run_scope",
        "parent": "is_current_run_nested",
        "turn_id": "get_current_turn_id",
    }
    assert {f.name for f in fields(agent_state.RunScope)} == set(readers)
    assert all(callable(getattr(agent_state, name)) for name in readers.values())


def test_the_ratchet_sees_a_revival():
    tree = ast.parse(
        "from x import current_ui\nstate.current_turn_id.get()\n"
        "__all__ = ['current_yolo']\nz = pending_turn_id.get()"
    )
    assert sorted(m for m in map(_mentions, ast.walk(tree)) if m) == [
        "current_turn_id",
        "current_ui",
        "current_yolo",
    ]
