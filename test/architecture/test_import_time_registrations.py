"""An import-time registration is named here, with the reason it happens at import.

Some wiring in zrb happens as a side effect of importing a module: a lower layer
exposes a seam (`register_agent_runner`, `register_in_flight_checker`, ...) and
the higher module that fills it calls the registration at its own module level,
because a lower layer may not import it (ADR-0047). Process-wide state is
installed the same way: the tool seed, the root group, `atexit` backstops.

That is correct, and it is also invisible. Nothing at the call site says that
the program now behaves differently once the module has been imported, whether or
not anyone calls into it, and a second registration into the same seam silently
replaces or doubles the first. `docs/architecture/0-system/bootstrap.md` is the
timeline that says when each one fires; this guard keeps it honest.

This walks every module under `src/zrb` for a call that runs while the module
loads (module level, inside an `if`/`try`/`with`/`for` there, a decorator, or a
class body; never a `def` or `lambda` body) and whose callee is a
registration: `register`, `register_*`, `set_seed`, `set_root_group` or
`apply_common_tools`. Each (file, callee) must be in `REGISTRATIONS`, with how
many times it is called and why it is not deferred.

**When this test fails** you added an import-time registration. First ask whether
it can wait: a registration inside the function that first needs it costs
nothing at startup and cannot be reordered by an import cycle. If it cannot, add
it to `REGISTRATIONS` with the reason, and to the table in
`docs/architecture/0-system/bootstrap.md`. An entry whose call was moved or
deleted fails until it is removed, so the list stays the whole truth.
"""

import ast
import re

from architecture_docs import ARCHITECTURE, REPO_ROOT

SRC = REPO_ROOT / "src" / "zrb"
BOOTSTRAP = ARCHITECTURE / "0-system" / "bootstrap.md"

# A callee is a registration when its last name is one of these, or `register`
# (`atexit.register`, `some_registry.register`) or starts with `register_`.
_SEAM_CALLEES = {"set_seed", "set_root_group", "apply_common_tools"}
_REGISTER = re.compile(r"^register(_\w+)?$")

# (path relative to src/zrb, callee as written) -> (how many calls, why it is
# made at import). A call count is part of the key's meaning: a second call in
# the same file is a second registration, and it must be named too.
REGISTRATIONS: dict[tuple[str, str], tuple[int, str]] = {
    (
        "llm/presentation/ui/fallback/interactive_runner.py",
        "register_default_interactive_runner",
    ): (
        1,
        "every chat task may run interactively, and it asks L0 for the runner "
        "instead of importing the session UI; the runner is a stand-in, so the UI "
        "loads when a session starts, and it never replaces one the application set",
    ),
    ("builtin/llm/chat.py", "apply_common_tools"): (
        1,
        "gives the chat task the shared tool providers and policy, and registers the "
        "default auto-approvals process-wide; storage only, nothing resolves",
    ),
    ("context/any_context.py", "register_load_error_printer"): (
        1,
        "`util/load.py` sits below the context layer, so the printer is handed up "
        "when `zrb_print` exists",
    ),
    ("llm/capabilities/hook/execution/executor.py", "atexit.register"): (
        1,
        "never block interpreter exit on an in-flight hook",
    ),
    ("llm/capabilities/lsp/manager/manager.py", "atexit.register"): (
        1,
        "the owning loop may be closed at exit, so only a synchronous kill can run",
    ),
    ("llm/capabilities/tool/ask.py", "register_always_auto_approve"): (
        1,
        "the question is the user interaction, so an approval prompt would repeat it",
    ),
    ("llm/capabilities/tool/delegate/background.py", "register_in_flight_checker"): (
        1,
        "hooks ask whether work is in flight without importing the tool layer",
    ),
    ("llm/capabilities/tool/plan/todo.py", "register_open_todo_probe"): (
        1,
        "the finish nudge lists open todos without importing the tool layer",
    ),
    ("llm/capabilities/tool/shell/background/registry.py", "atexit.register"): (
        1,
        "backstop: kill background shell processes the session did not stop",
    ),
    (
        "llm/capabilities/tool/shell/background/registry.py",
        "register_in_flight_checker",
    ): (1, "hooks ask whether work is in flight without importing the tool layer"),
    (
        "llm/capabilities/tool/shell/background/registry.py",
        "register_unread_handle_probe",
    ): (
        1,
        "hooks list finished background commands nobody has read, tool layer unseen",
    ),
    ("llm/capabilities/tool/web/browser_session.py", "atexit.register"): (
        1,
        "close the one browser session per process at exit (ADR-0140)",
    ),
    ("llm/engine/agent/__init__.py", "register_agent_runner"): (
        1,
        "L0 callers reach the engine through `agent_runner` without importing it",
    ),
    ("llm/engine/agent/hook_agent.py", "register_agent_hook_builder"): (
        1,
        "the hook package builds agent hooks without importing the engine",
    ),
    ("llm/engine/agent/tool_seed.py", "tool_registry.set_seed"): (
        1,
        "an agent hook runs outside any task run and must still see the built-ins; "
        "the seed itself is lazy",
    ),
    ("llm/orchestration/subagent/live_session.py", "register_live_session_registry"): (
        1,
        "L0 tools reach live sub-agent sessions through `delegation_api`",
    ),
    ("llm/orchestration/subagent/live_session.py", "register_start_titling"): (
        1,
        "L0 tools start session titling through `delegation_api`",
    ),
    ("llm/orchestration/subagent/manager/manager.py", "apply_common_tools"): (
        1,
        "gives the sub-agent manager the shared tool providers; storage only",
    ),
    ("llm/orchestration/subagent/manager/manager.py", "register_subagent_manager"): (
        1,
        "L0 tools reach the manager through `delegation_api`",
    ),
    ("llm/presentation/ui/multi/multi_ui.py", "register_ui_combiner"): (
        1,
        "the L0 resolver builds a `MultiUI` without importing presentation",
    ),
    ("llm/presentation/ui/multi/multi_ui.py", "register_ui_main_getter"): (
        1,
        "the L0 resolver picks a `MultiUI`'s main member without importing it",
    ),
    ("runner/cli.py", "set_root_group"): (
        1,
        "the tree the task tools walk, registered where it is built",
    ),
}


def _callee(func: ast.expr) -> str | None:
    """The dotted name a call is written with (`atexit.register`), else None."""
    parts: list[str] = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if not isinstance(func, ast.Name):
        return None
    parts.append(func.id)
    return ".".join(reversed(parts))


def _is_registration(callee: str) -> bool:
    last = callee.rsplit(".", 1)[-1]
    return last in _SEAM_CALLEES or _REGISTER.match(last) is not None


def _import_time_calls(tree: ast.Module) -> list[str]:
    """Registrations that run while the module loads, as written, one per call."""
    found: list[str] = []

    def note(callee: str | None) -> None:
        if callee is not None and _is_registration(callee):
            found.append(callee)

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # The decorators run at import, and so does a class body; a function
            # body does not.
            for decorator in node.decorator_list:
                if isinstance(decorator, (ast.Name, ast.Attribute)):
                    note(_callee(decorator))  # `@register_tool`
                else:
                    visit(decorator)
            if isinstance(node, ast.ClassDef):
                for statement in node.body:
                    visit(statement)
            return
        if isinstance(node, ast.Lambda):
            return
        if isinstance(node, ast.Call):
            note(_callee(node.func))
        for child in ast.iter_child_nodes(node):
            visit(child)

    for statement in tree.body:
        visit(statement)
    return found


def _found() -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(SRC).as_posix()
        for callee in _import_time_calls(tree):
            counts[(rel, callee)] = counts.get((rel, callee), 0) + 1
    return counts


def test_every_import_time_registration_is_named():
    unexpected = sorted(
        f"{path}: {callee} x{count}"
        for (path, callee), count in _found().items()
        if (path, callee) not in REGISTRATIONS
    )
    assert unexpected == [], (
        "These calls register something while their module is imported. If the "
        "registration can wait for the function that first needs it, move it there. "
        "Otherwise add (file, callee) to REGISTRATIONS with the reason, and a row "
        "to docs/architecture/0-system/bootstrap.md:\n" + "\n".join(unexpected)
    )


def test_a_registration_is_not_called_more_often_than_named():
    """A second call into the same file is a second registration."""
    found = _found()
    drifted = sorted(
        f"{path}: {callee} is called {found[(path, callee)]}x, listed {listed}x"
        for (path, callee), (listed, _) in REGISTRATIONS.items()
        if (path, callee) in found and found[(path, callee)] != listed
    )
    assert drifted == [], "Update the count in REGISTRATIONS:\n" + "\n".join(drifted)


def test_the_list_keeps_nothing_that_moved_or_was_deleted():
    """An entry with no call behind it is a stale excuse, and a stale excuse is
    how a list like this stops being read."""
    found = _found()
    stale = sorted(
        f"{path}: {callee}"
        for (path, callee) in REGISTRATIONS
        if (path, callee) not in found
    )
    assert stale == [], (
        "These REGISTRATIONS entries no longer match an import-time call; delete "
        "them so the list stays tight (and drop the row in bootstrap.md):\n"
        + "\n".join(stale)
    )


def test_the_bootstrap_page_names_every_registering_module():
    """The timeline is the reader's way in; a module missing from it is unexplained."""
    page = BOOTSTRAP.read_text(encoding="utf-8")
    missing = sorted(
        {
            f"src/zrb/{path}"
            for path, _ in REGISTRATIONS
            if f"src/zrb/{path}" not in page
        }
    )
    assert missing == [], (
        "docs/architecture/0-system/bootstrap.md does not name these modules in its "
        f"registration table: {missing}"
    )
