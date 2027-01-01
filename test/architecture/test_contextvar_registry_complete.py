"""`zrb.contextvars` indexes every `ContextVar` in zrb, or says why it does not.

ADR-0004 makes `src/zrb/contextvars.py` the canonical registry: "you must
consult the registry to know what is in scope". A registry that misses a var is
worse than none, because a reader trusts its silence. Ten vars were missing when
this guard was added: five public ones an embedder binds (`current_hook_state_observer`,
`current_shell_cut_signal`, ...) and five private
ones.

This walks every module under `src/zrb` for a `ContextVar(...)` definition. Each
one is either re-exported from `zrb.contextvars` (imported there and listed in
`__all__`), or named in `PRIVATE` with the reason it is not.

**When this test fails** you added a `ContextVar`. If a caller outside its module
may read or bind it, re-export it from `zrb.contextvars`, add it to `__all__`, to
`expected` in `test/test_contextvars_index.py` and to the table in
`docs/technical-specs/context-propagation.md`. If it is private to its module (a
`_` name reached only through that module's own accessors), add it to `PRIVATE`
with one line saying why exporting it would be wrong.
"""

import ast

from contextvar_scan import SRC, definitions, parse

REGISTRY = SRC / "contextvars.py"

# (path relative to src/zrb, variable name) -> why it is not in the registry.
# A private var stays out so that the registry's `__all__` is the surface an
# embedder may bind, not every cell the engine keeps for itself.
PRIVATE = {
    ("llm/contracts/memory/store.py", "_as_of_day"): (
        "the day a memory review is dated by, bound only by `store.as_of()` "
        "and read through `store.today()`"
    ),
    ("llm/capabilities/hook/execution/hook_deadline.py", "_current_hook_deadline"): (
        "the budget a fire-and-forget hook runs under, bound only by "
        "`hook_deadline()` and read through `get_hook_deadline()`"
    ),
    ("llm/capabilities/hook/manager/execution.py", "_active_hook_scopes"): (
        "the run scopes inside a hook chain, read by `_run_hook_chain` alone so "
        "only the outermost chain reports a hook's name"
    ),
    ("llm/capabilities/tool/delegate/background.py", "_own_background_handles"): (
        "this session's background-delegation handles, reached through "
        "`register_background_handle` / `get_own_background_handles`"
    ),
    ("llm/contracts/shared/ambient_state.py", "_current_session"): (
        "the conversation's display name, reached through "
        "`get_current_context_session` / `set_current_session`, which are exported"
    ),
    ("llm/engine/agent/run/sdk_retry_notice.py", "_current_watch"): (
        "the request whose SDK retries are drawn, bound only by "
        "`watch_sdk_retries()` and read by the SDK logger filter"
    ),
    ("llm/contracts/shared/usage_log/context.py", "_current_component"): (
        "the usage line's component tag, bound only by `usage_component()`"
    ),
    ("llm/contracts/shared/usage_log/context.py", "_current_caller"): (
        "the usage line's caller tag, bound only by `usage_caller()`"
    ),
    (
        "llm/orchestration/task/chat/conversation_wiring.py",
        "_current_conversation_wiring",
    ): (
        "the web conversation a shared chat task runs for, bound only by "
        "`conversation_wiring_scope()` and read through `get_conversation_wiring`"
    ),
    ("llm/engine/agent/run/tool_capabilities.py", "_capabilities"): (
        "the run's tool-name -> capability map, reached through "
        "`register_tool_capabilities` / `get_tool_capability`"
    ),
    ("llm/capabilities/sandbox/os_sandbox.py", "_pinned_shell_containment"): (
        "the conversation's Turn-1 pinned containment state, bound only by "
        "`pinned_shell_containment()` around prompt rendering so the prompt "
        "prefix stays byte-identical across turns"
    ),
    ("llm/capabilities/hook/builtin/memory_cue.py", "_current_guard_batch_id"): (
        "the active PreToolUse tool-call batch id, bound only by "
        "`cue_guard_batch()` / `cue_guard_step_batch()` and read inside `memory_cue`"
    ),
}


def _exported() -> set[str]:
    """Names the registry both imports and lists in `__all__`."""
    tree = parse(REGISTRY)
    imported: set[str] = set()
    listed: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            imported.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        ):
            assert isinstance(node.value, ast.List)
            listed.update(
                element.value
                for element in node.value.elts
                if isinstance(element, ast.Constant)
            )
    return imported & listed


def test_every_context_var_is_in_the_registry_or_named_private():
    exported = _exported()
    missing = sorted(
        f"{path}:{line}: {name}"
        for (path, name), line in definitions().items()
        if name not in exported and (path, name) not in PRIVATE
    )
    assert missing == [], (
        "These ContextVars are not re-exported from `zrb.contextvars` (ADR-0004). "
        "Export each one there, or, if it is private to its module, add it to "
        "PRIVATE in this file with the reason:\n" + "\n".join(missing)
    )


def test_a_private_var_is_not_also_exported():
    """A private var that was exported since is a stale excuse."""
    exported = _exported()
    stale = sorted(name for _, name in PRIVATE if name in exported)
    assert stale == [], f"These PRIVATE entries are now exported; delete them: {stale}"


def test_private_list_names_only_vars_that_exist():
    """A renamed or deleted var must leave the list, or the list stops being read."""
    found = set(definitions())
    gone = sorted(
        f"{path}: {name}" for path, name in PRIVATE if (path, name) not in found
    )
    assert gone == [], f"These PRIVATE entries name no ContextVar; delete them: {gone}"


def test_private_vars_are_underscore_names():
    """The allowlist is for module-internal cells; a public name belongs in the
    registry, not here."""
    public = sorted(name for _, name in PRIVATE if not name.startswith("_"))
    assert public == [], f"Export these from `zrb.contextvars` instead: {public}"


def test_the_registry_owns_no_state():
    """The index re-exports, it never creates a parallel var (see also
    `test/test_contextvars_index.py`)."""
    own = sorted(name for path, name in definitions() if path == "contextvars.py")
    assert own == [], f"zrb/contextvars.py defines vars of its own: {own}"
