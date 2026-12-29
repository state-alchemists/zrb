"""Per-session todo tools (TodoWrite/TodoRead) over the store in ``todo_store``."""

from __future__ import annotations

from typing import Annotated, Callable, cast

from pydantic import Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.plan.todo_store import (  # noqa: F401
    TodoDocument,
    TodoEntry,
    TodoInput,
    TodoManager,
    TodoStats,
    TodoStoreUnavailable,
    todo_manager,
)
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import get_current_tool_session
from zrb.llm.contracts.shared.in_flight_work import register_open_todo_probe

_STATUS_CHARS = {
    "completed": "[+]",
    "in_progress": "[>]",
    "pending": "[ ]",
    "cancelled": "[-]",
}
_VALID_TODO_KEYS = frozenset({"id", "content", "status"})
_COMMON_MISTAKES: dict[str, str] = {
    "description": "content",
    "title": "content",
    "name": "content",
    "task": "content",
    "summary": "content",
    "text": "content",
}

_STATUS_ICONS = {
    "completed": "✅",
    "in_progress": "🔄",
    "pending": "  ",
    "cancelled": "✗",
}


def todo_summary(todo_data: TodoDocument) -> str:
    """`2/5, 40%, ✅ 2 completed  ☐ 3 pending` — the counts both views open with.

    Public because the `/todo` panel and the mid-turn transcript block show the
    same numbers: one renderer means the panel cannot disagree with the block
    the user read a moment earlier.
    """
    total = todo_data["total"]
    done = todo_data["completed"]
    parts = [f"{done}/{total}"]
    if total > 0:
        parts.append(f"{int((done / total) * 100)}%")
    counts = _todo_counts(todo_data)
    if counts:
        parts.append(counts)
    return ", ".join(parts)


def todo_entry_lines(todo_data: TodoDocument) -> list[str]:
    """One line per todo: its status icon, its id, and what it says."""
    return [
        f"  {_STATUS_ICONS.get(todo['status'], '  ')} [{todo['id']}] {todo['content']}"
        for todo in todo_data.get("todos", [])
    ]


async def write_todos(
    todos: Annotated[
        list[dict[str, object]],
        Field(
            description=(
                '{content, status: "pending"(default)|"in_progress"|"completed"|'
                '"cancelled", id: auto if omitted}'
            )
        ),
    ],
    session: Annotated[str, Field(description="Defaults to the current session.")] = "",
    replace: Annotated[
        bool, Field(description="True overwrites the list; False merges.")
    ] = True,
) -> str:
    """
    Creates or replaces the session todo list.
    To advance status, call again with the full list (replace=True).

    Reach for it whenever the work has more than one step to track — a sweep
    over several files, a review whose findings still have to be fixed, a build
    running while other work continues. It is the only place the user sees what
    is left, so it is written when the steps are chosen and refreshed at each
    status change; a list left stale reads as work that stopped.

    Mark an item `completed` only once its work is done *and* verified — the
    test run, the read-back, the grep. Never on intent, and never because the
    edit that should accomplish it has landed. An item whose verification is
    still outstanding stays `in_progress`; one that is blocked stays
    `in_progress` and gains a follow-up item naming the blocker.

    A write that removes tasks the list held still happens, and the result then
    names them with their text. The store keeps no history of a removed task, so
    that reply is the only copy left: a replacement nobody meant can be undone
    in the same turn. A status change, a task reworded under its id, and a list
    re-sent with its entries renumbered never raise the note.
    """
    session_name = session or get_current_tool_session()

    error = _validate_todo_keys(todos)
    if error:
        return error

    # Read before writing. The store keeps no history, so a task this write
    # removes exists nowhere else once it lands.
    before = _snapshot_tasks(todo_manager.get_todos(session_name))
    try:
        result = todo_manager.write_todos(
            session_name, cast("list[TodoInput]", todos), replace
        )
    except OSError as e:
        return _unwritable(e)
    verb = "updated" if replace else "merged"
    _broadcast_todo_progress(
        result, change_description=f"📋 Todo list {verb} ({len(todos)} items)"
    )
    report = _format_write_result(session_name, result)
    dropped = _dropped_tasks(before, result)
    if not dropped:
        return report
    return "\n".join((report, _dropped_warning(dropped)))


async def get_todos(
    session: Annotated[str, Field(description="Defaults to the current session.")] = "",
) -> str:
    """
    Returns the current todo list and progress summary.

    Re-read it before reporting progress or choosing the next step; the list is
    the plan, not the conversation's memory of it.
    """
    session_name = session or get_current_tool_session()

    result = todo_manager.get_todos(session_name)

    if not result or not result.get("todos"):
        return f"No todos for session '{session_name}'. Use `write_todos` to create a plan."

    lines = [
        f"[{session_name}] Progress: {result['completed']}/{result['total']} done, {result['in_progress']} in progress, {result['pending']} pending",
        f"Updated: {result.get('updated_at', result.get('created_at', 'N/A'))}",
    ]
    for todo in result.get("todos", []):
        status_char = _STATUS_CHARS.get(todo["status"], "[?]")
        lines.append(
            f"  {status_char} [{todo['id']}] {todo['content']} -> {todo['status']}"
        )

    if result["total"] > 0:
        progress = (result["completed"] / result["total"]) * 100
        lines.append(f"\nProgress: {progress:.0f}%")

    return "\n".join(lines)


def list_open_todo_texts() -> list[str]:
    """The current session's todo texts that are neither completed nor cancelled."""
    document = todo_manager.get_todos(get_current_tool_session())
    if not document:
        return []
    return [
        todo["content"]
        for todo in document.get("todos", [])
        if todo["status"] not in ("completed", "cancelled")
    ]


register_open_todo_probe("todo", list_open_todo_texts)

write_todos.__name__ = "TodoWrite"
get_todos.__name__ = "TodoRead"
tag(write_todos, Capability.META)
tag(get_todos, Capability.META)


def create_plan_tools() -> list:
    """Return the planning tools (TodoWrite subsumes status changes and clearing)."""
    return [write_todos, get_todos]


def _validate_todo_keys(todos: list[dict[str, object]]) -> str | None:
    """Return an error string if any todo has an unknown key, else None."""
    for i, todo in enumerate(todos):
        unknown = set(todo) - _VALID_TODO_KEYS
        if not unknown:
            continue
        hints = []
        for bad_key in sorted(unknown):
            suggestion = _COMMON_MISTAKES.get(bad_key)
            if suggestion:
                hints.append(f"  - '{bad_key}' should be '{suggestion}'")
            else:
                hints.append(f"  - '{bad_key}' is not a recognized key")
        lines = [
            f"Error: Todo #{i + 1} contains invalid key(s):",
            *hints,
            "",
            "Each todo is a dict with these keys:",
            "  - content (str): description of the task",
            "  - status  (str): pending | in_progress | completed | cancelled",
            "  - id      (str, optional): unique identifier (auto-assigned if omitted)",
            "",
            "[SYSTEM SUGGESTION]: Use the exact keys above. Example:",
            '  write_todos(todos=[{"content": "Fix login bug", "status": "pending"},',
            '              {"content": "Add tests", "status": "pending"}])',
        ]
        return "\n".join(lines)
    return None


def _unwritable(error: OSError) -> str:
    """The list could not be persisted: say so, and keep it in memory.

    The cache still holds what the model wrote, so the list stays readable for
    this session; nothing reached the disk, and the model must not believe
    otherwise.
    """
    return (
        f"[SYSTEM SUGGESTION]: the todo store could not be written ({error}). "
        "Nothing was saved, and the list will be lost when this session ends. "
        "Do not retry: report it to the user and carry on with the list you have."
    )


def _broadcast_todo_progress(
    todo_data: TodoDocument,
    change_description: str = "",
) -> None:
    """Push the todo list, headed by ``change_description``, to the active UI."""
    text = _render_todo_progress(todo_data, change_description)
    ui = get_current_ui()
    if ui is not None:
        ui.append_to_output(f"\n  {text}", kind="todo_progress")


def _render_todo_progress(
    todo_data: TodoDocument,
    change_description: str = "",
) -> str:
    """Render the todo list for the UI, ending with a ``~DATA~`` JSON line
    for the web frontend."""
    lines = []
    if change_description:
        lines.append(change_description)
        lines.append("")
    if todo_data["total"] > 0:
        lines.append(f"📋 Todo List ({todo_summary(todo_data)})")
        lines.extend(todo_entry_lines(todo_data))
    else:
        lines.append("📋 Todo list is empty")
    lines.append(_todo_data_line(todo_data))
    return "\n".join(lines)


def _todo_data_line(todo_data: TodoDocument) -> str:
    """The `~DATA~` line the web frontend parses out of the same text."""
    return (
        f'~DATA~{{"total":{todo_data["total"]},'
        f'"completed":{todo_data["completed"]},'
        f'"in_progress":{todo_data["in_progress"]},'
        f'"pending":{todo_data["pending"]}}}'
    )


def _format_write_result(session_name: str, result: TodoDocument) -> str:
    lines = [
        f"[{session_name}] {result['completed']}/{result['total']} done, {result['in_progress']} in progress"
    ]
    for todo in result.get("todos", []):
        status_char = _STATUS_CHARS.get(todo["status"], "[?]")
        lines.append(f"  {status_char} [{todo['id']}] {todo['content']}")
    lines.append(
        "\nCall `write_todos` again with the full list to change status "
        "(it replaces by default); `get_todos` to check state."
    )
    return "\n".join(lines)


def _snapshot_tasks(document: TodoDocument | None) -> list[TodoEntry]:
    """The list as it stands, copied: a merge rewrites its entries in place."""
    if not document:
        return []
    return cast("list[TodoEntry]", [dict(todo) for todo in document.get("todos", [])])


def _dropped_tasks(before: list[TodoEntry], after: TodoDocument) -> list[TodoEntry]:
    """The tasks *after* no longer holds, each survivor claimed by one entry.

    Three rewrites are not a drop: a status change keeps the id, a reworded task
    keeps the id, and a `replace` that renumbers auto-assigned ids keeps the
    text. Each survivor is claimed by exactly one entry before it, in the order
    that keeps those apart: unchanged, then reworded under its own id, then
    renumbered, then whatever is left.

    Membership in two sets would not do. The store numbers auto ids by position,
    so dropping the middle of a list hands a survivor the dropped task's id, and
    a set of kept ids calls the removed task kept. Matching the other way round
    is no better: a task reworded to the words another task used to have claims
    that task's entry, and the other task's own reword then reads as a removal.
    """
    survivors = list(after.get("todos", []))
    present = {kept["id"] for kept in survivors}
    unmatched: list[TodoEntry] = []
    for todo in before:
        if (
            _take_matching(survivors, lambda kept, todo=todo: _is_unchanged(kept, todo))
            is None
        ):
            unmatched.append(todo)
    remaining: list[TodoEntry] = []
    for todo in unmatched:
        accepts = lambda kept, todo=todo: _is_reword(kept, todo, before, present)
        if _take_matching(survivors, accepts) is None:
            remaining.append(todo)
    still: list[TodoEntry] = []
    for todo in remaining:
        if (
            _take_matching(survivors, lambda kept, todo=todo: _is_same_text(kept, todo))
            is None
        ):
            still.append(todo)
    return [
        todo
        for todo in still
        if _take_matching(survivors, lambda kept, todo=todo: kept["id"] == todo["id"])
        is None
    ]


def _is_unchanged(kept: TodoEntry, todo: TodoEntry) -> bool:
    """The same task: same id, same words."""
    return kept["id"] == todo["id"] and _is_same_text(kept, todo)


def _is_same_text(kept: TodoEntry, todo: TodoEntry) -> bool:
    return _task_text(kept["content"]) == _task_text(todo["content"])


def _is_reword(
    kept: TodoEntry,
    todo: TodoEntry,
    before: list[TodoEntry],
    present: set[str],
) -> bool:
    """*todo* reworded under its own id, in an entry whose words are nobody's.

    The words of a second task mean this entry is a renumber's hand-over, unless
    that second task kept an id of its own — then the words on this id are the
    reword, and the second task is accounted for elsewhere.
    """
    if kept["id"] != todo["id"] or _is_same_text(kept, todo):
        return False
    text = _task_text(kept["content"])
    owner = next(
        (
            other
            for other in before
            if other is not todo and _task_text(other["content"]) == text
        ),
        None,
    )
    # A digits-only id is the store's own numbering, assigned by position, so a
    # survivor carrying it may be a later task shifted up: only an entry whose
    # words are nobody's is a reword. Any other id is the writer's own and
    # survives the write, which settles the match on its own.
    if _is_auto_id(todo):
        return owner is None
    return True


def _is_auto_id(todo: TodoEntry) -> bool:
    """Whether the store numbered this task itself.

    A written id is the caller's own, so it survives a write and settles a match
    on its own; a store number is positional, and a renumber recycles it. The
    entry records which it is from the write that made it. A file written before
    that record existed falls back to the digits the store issues.
    """
    recorded = todo.get("auto_id")
    if recorded is not None:
        return bool(recorded)
    return todo["id"].isdigit()


def _take_matching(
    survivors: list[TodoEntry], predicate: Callable[[TodoEntry], bool]
) -> TodoEntry | None:
    """Claim and return the first survivor *predicate* accepts."""
    for index, kept in enumerate(survivors):
        if predicate(kept):
            return survivors.pop(index)
    return None


def _task_text(content: str) -> str:
    """A task's words, with runs of whitespace collapsed and case folded."""
    return " ".join(content.split()).casefold()


def _dropped_warning(dropped: list[TodoEntry]) -> str:
    """Name the tasks a write removed, and the way to put them back."""
    lines = [
        "[SYSTEM SUGGESTION]: these tasks were in the list and this write no "
        "longer holds them, and the store keeps no copy of them:",
        *(f"  [{todo['id']}] {todo['content']} ({todo['status']})" for todo in dropped),
        "If that was not intended, call `write_todos` again with the full list — "
        "these included — and `replace=True`.",
    ]
    return "\n".join(lines)


def _todo_counts(todo_data: TodoDocument) -> str:
    """The status counts, finished work first; a status with no todos is silent."""
    parts = []
    if todo_data["completed"]:
        parts.append(f"✅ {todo_data['completed']} completed")
    if todo_data["in_progress"]:
        parts.append(f"🔄 {todo_data['in_progress']} in progress")
    if todo_data["pending"]:
        parts.append(f"☐ {todo_data['pending']} pending")
    if todo_data.get("cancelled", 0):
        parts.append(f"✗ {todo_data['cancelled']} cancelled")
    return "  ".join(parts)
