"""A `ContextVar` write is scoped, or it is named here as a known leak.

ADR-0004: "every write must be scoped, or it leaks into sibling runs". A write
is scoped when it is `scoped(var, value)` (`zrb.util.contextvar_scope`) or a
`token = var.set(...)` whose function resets that token (or hands the token to
the caller that will). A bare `var.set(value)` discards the token: nothing ever
restores it, so the value outlives the block that meant it and reaches whatever
the context is copied into next.

This walks every module under `src/zrb` and flags, by (file, enclosing function):

* a `.set(...)` on a known `ContextVar` whose token is thrown away, or kept
  without a `reset(token)` or a `return` of it in the same function; and
* a call to one of the `WRAPPERS`, the `set_*` helpers in `ambient_state.py`
  that wrap such a write, so the callers that make a leak by delegation are as
  visible as the helper.

The sites in `UNSCOPED` are the writes that exist today. Each one is deliberate:
the value is meant to last the rest of the turn, the chat session or the
process-wide default, because the thing that owns the context's lifetime is
above it. **The list must only shrink.** A new bare write is not added here to
make the test pass; it is rewritten with `scoped()` or a token/reset pair. An
entry whose site was fixed or deleted fails the second test until it is removed,
so a register like this does not stop being read.
"""

import ast

from contextvar_scan import SRC, definitions, parse, relative

# The helpers in `ambient_state.py` that wrap a bare `var.set(...)`.
WRAPPERS = {
    "set_active_worktree",
    "set_current_session",
    "set_current_tool_session",
    "set_input_provenance",
    "set_interactive_mode",
}

_AMBIENT = "llm/contracts/shared/ambient_state.py"

# (path relative to src/zrb, enclosing function) -> why the write is not scoped.
# Only shrink this: see the module docstring.
UNSCOPED = {
    (_AMBIENT, "set_interactive_mode"): "wrapper; the caller owns the lifetime",
    (_AMBIENT, "set_input_provenance"): "wrapper; the caller owns the lifetime",
    (_AMBIENT, "set_current_session"): "wrapper; the caller owns the lifetime",
    (_AMBIENT, "set_current_tool_session"): "wrapper over set_current_session",
    (_AMBIENT, "set_active_worktree"): "wrapper; the caller owns the lifetime",
    (
        "llm/capabilities/prompt/live_context/context.py",
        "_wire_ambient_state",
    ): "binds the session and interactive flag for the rest of the turn's context",
    (
        "llm/capabilities/prompt/live_context/context.py",
        "_render_worktree_and_input_lines",
    ): "clears a worktree whose directory is gone, so the next read is not stale",
    (
        "llm/capabilities/tool/delegate/fan_out_isolation.py",
        "enter_task_worktree",
    ): "blanks and restores the parent's worktree by hand around a failed enter",
    (
        "llm/capabilities/tool/delegate/worktree.py",
        "_create_worktree",
    ): "EnterWorktree: the worktree lasts until ExitWorktree",
    (
        "llm/capabilities/tool/delegate/worktree.py",
        "_resume_worktree",
    ): "EnterWorktree: the worktree lasts until ExitWorktree",
    (
        "llm/capabilities/tool/delegate/worktree.py",
        "exit_worktree",
    ): "ExitWorktree ends what EnterWorktree began",
    (
        "llm/capabilities/tool/delegate/background.py",
        "register_background_handle",
    ): "creates the session's handle set once; the set itself is what is mutated",
    (
        "llm/engine/agent/run/runner.py",
        "run_agent",
    ): "a top-level turn starts with no reply emotion; the run's context ends it",
    (
        "llm/engine/agent/run/tool_capabilities.py",
        "register_tool_capabilities",
    ): "replaces the run's map each round; the run's context ends it",
    (
        "llm/engine/agent/run/turn_output.py",
        "apply_spoken_reply_output",
    ): "writes the reply's emotion inside the run's own context",
    (
        "llm/presentation/emotion/feature.py",
        "handle_stream_start",
    ): "clears the emotion as a reply starts; the run's context ends it",
    (
        "llm/presentation/emotion/reply.py",
        "_handle_emotion",
    ): "writes the emotion the model's reply opens with",
}


def _enclosing_functions(tree: ast.Module):
    """Yield `(node, enclosing function name or "<module>")` for every node."""

    def walk(node: ast.AST, owner: str):
        yield node, owner
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node.name
        for child in ast.iter_child_nodes(node):
            yield from walk(child, owner)

    yield from walk(tree, "<module>")


def _called_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _set_target(call: ast.Call) -> str | None:
    """The variable name `x` in `x.set(...)` / `mod.x.set(...)`, else None."""
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "set"):
        return None
    owner = func.value
    if isinstance(owner, ast.Name):
        return owner.id
    if isinstance(owner, ast.Attribute):
        return owner.attr
    return None


def _function_closes(function: ast.AST, token: str) -> bool:
    """Whether `function` resets `token` or returns something holding it."""
    for node in ast.walk(function):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "reset"
            and any(isinstance(a, ast.Name) and a.id == token for a in node.args)
        ):
            return True
        if isinstance(node, ast.Return) and node.value is not None:
            if any(
                isinstance(n, ast.Name) and n.id == token for n in ast.walk(node.value)
            ):
                return True
    return False


def _unscoped_sites() -> dict[tuple[str, str], list[int]]:
    var_names = {name for _, name in definitions()}
    found: dict[tuple[str, str], list[int]] = {}
    for path in sorted(SRC.rglob("*.py")):
        tree = parse(path)
        parents: dict[ast.AST, ast.AST] = {}
        functions: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in ast.walk(node):
                    functions[child] = node
        for node, owner in _enclosing_functions(tree):
            if not isinstance(node, ast.Call):
                continue
            leaks = False
            if _called_name(node) in WRAPPERS and _set_target(node) is None:
                leaks = True
            elif _set_target(node) in var_names:
                parent = parents.get(node)
                token = (
                    parent.targets[0].id
                    if isinstance(parent, ast.Assign)
                    and len(parent.targets) == 1
                    and isinstance(parent.targets[0], ast.Name)
                    else None
                )
                function = functions.get(node)
                leaks = token is None or function is None
                if not leaks:
                    leaks = not _function_closes(function, token)  # type: ignore[arg-type]
            if leaks:
                found.setdefault((relative(path), owner), []).append(node.lineno)
    return found


def test_every_context_var_write_is_scoped_or_named():
    unexpected = sorted(
        f"{path}:{lines[0]}: {function}"
        for (path, function), lines in _unscoped_sites().items()
        if (path, function) not in UNSCOPED
    )
    assert unexpected == [], (
        "These ContextVar writes are neither `scoped(var, value)` nor a "
        "`token = var.set(...)` reset in the same function (ADR-0004), so the "
        "value leaks into whatever the context is copied into next. Wrap the "
        "block in `scoped()` from `zrb.util.contextvar_scope`; do not add the "
        "site to UNSCOPED, which must only shrink:\n" + "\n".join(unexpected)
    )


def test_unscoped_list_keeps_nothing_that_was_fixed():
    """An entry whose write is now scoped, or gone, is a stale excuse."""
    live = set(_unscoped_sites())
    stale = sorted(
        f"{path}: {function}"
        for path, function in UNSCOPED
        if (path, function) not in live
    )
    assert stale == [], (
        "These UNSCOPED entries no longer have a bare ContextVar write; delete "
        f"them so the list stays tight: {stale}"
    )


def test_wrappers_are_still_defined_in_ambient_state():
    """A renamed wrapper would make the call check a silent no-op."""
    tree = parse(SRC / _AMBIENT)
    defined = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert sorted(WRAPPERS - defined) == []
