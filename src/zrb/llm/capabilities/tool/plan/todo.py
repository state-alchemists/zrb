"""Per-session todo tools (TodoWrite/TodoRead), persisted at
``~/.zrb/todos/{session_name}.json``."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Annotated, TypedDict, cast

from pydantic import Field

from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import get_current_tool_session
from zrb.util.string.conversion import to_safe_filename


class TodoInput(TypedDict, total=False):
    """One todo as the model sends it; `id` is auto-assigned when omitted."""

    id: str
    content: str
    status: str


class TodoEntry(TypedDict):
    """One stored todo: the model's fields, with its id and creation time settled."""

    id: str
    content: str
    status: str
    created_at: str


class TodoStats(TypedDict):
    """Counts by status, recomputed on every write."""

    total: int
    completed: int
    in_progress: int
    pending: int
    cancelled: int


class TodoDocument(TodoStats, total=False):
    """A session's todo list: the entries, their timestamps, and the counts."""

    todos: list[TodoEntry]
    created_at: str
    updated_at: str


class TodoStoreUnavailable(OSError):
    """The todo store's directory cannot be resolved, so the store is unusable.

    This module sits on a chat module's import path (`/todo` and the `TodoWrite`
    tool both reach it), and an import must not touch the filesystem or fail
    when the home directory cannot be determined — a Windows runner that passes
    no `USERPROFILE` is exactly that case. The directory is therefore resolved
    on first use, and this is what a caller sees when that resolution fails.
    """


class TodoManager:
    """Singleton holding each session's todo list, persisted to disk."""

    _instance: TodoManager | None = None
    _todos: dict[str, TodoDocument]  # session_name -> todo_data
    _todo_dir: Path | None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._todos = {}
            # Resolved on first use, not here: this module is imported on a chat
            # module's import path, and an import must not touch the filesystem
            # or fail when the home directory cannot be determined.
            cls._instance._todo_dir = None
        return cls._instance

    @property
    def todo_dir(self) -> Path:
        """Directory todo files are persisted under, resolved on first use.

        Every way this can fail — no home directory to ask for, a `.zrb` that is
        a file rather than a directory, a disk with no room — is reported as
        `TodoStoreUnavailable`, so `/todo` and the tools answer instead of
        raising out of the turn.
        """
        if self._todo_dir is None:
            try:
                home = Path.home()
            except (OSError, RuntimeError) as e:
                raise TodoStoreUnavailable(
                    f"the home directory could not be determined: {e}"
                ) from e
            todo_dir = home / ".zrb" / "todos"
            try:
                todo_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise TodoStoreUnavailable(
                    f"the todo directory could not be created: {e}"
                ) from e
            self._todo_dir = todo_dir
        return self._todo_dir

    @todo_dir.setter
    def todo_dir(self, value: Path | None) -> None:
        """Point the store elsewhere; ``None`` clears the resolution for the next use."""
        self._todo_dir = value

    @property
    def todos(self) -> dict[str, TodoDocument]:
        """The in-memory per-session todo cache."""
        return self._todos

    @todos.setter
    def todos(self, value: dict[str, TodoDocument]) -> None:
        self._todos = value

    def write_todos(
        self,
        session_name: str,
        todos: list[TodoInput],
        replace: bool = True,
    ) -> TodoDocument:
        """Write todos for a session and return the list with metadata."""
        now = datetime.now().isoformat()
        existing = self.get_todos(session_name) if not replace else None
        existing_todos = (
            {t["id"]: t for t in existing.get("todos", [])} if existing else {}
        )

        new_todos = self._merge_todo_entries(todos, existing_todos, replace, now)
        new_todos.sort(key=self._sort_key)

        stats = self._compute_stats(new_todos)
        result: TodoDocument = {
            "todos": new_todos,
            "created_at": existing.get("created_at", now) if existing else now,
            "updated_at": now,
            **stats,
        }

        self._todos[session_name] = result
        self.save_todos(session_name)
        return result

    def _merge_todo_entries(
        self,
        todos: list[TodoInput],
        existing_todos: dict[str, TodoEntry],
        replace: bool,
        now: str,
    ) -> list[TodoEntry]:
        new_todos: list[TodoEntry] = []
        used_ids: set[str] = set()
        for i, todo in enumerate(todos):
            todo_id = todo.get("id") or ""
            if not todo_id or todo_id in used_ids:
                todo_id = self._next_auto_id(i, existing_todos, used_ids)
            used_ids.add(todo_id)
            new_todos.append(
                self._create_todo_entry(todo, todo_id, existing_todos, replace, now)
            )
        if not replace and existing_todos:
            seen = {t["id"] for t in new_todos}
            new_todos.extend(t for tid, t in existing_todos.items() if tid not in seen)
        return new_todos

    def get_todos(self, session_name: str) -> TodoDocument | None:
        """Get a session's todos (loading from disk if uncached), or None."""
        if session_name in self._todos:
            return self._todos[session_name]

        try:
            todo_file = self.get_todo_file(session_name)
        except TodoStoreUnavailable:
            return None
        if todo_file.exists():
            try:
                with open(todo_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self._todos[session_name] = data
                    return data
            except Exception as e:
                zrb_print(
                    f"Warning: Failed to load todos for {session_name}: {e}", plain=True
                )
        return None

    def get_todo_file(self, session_name: str) -> Path:
        """Get the file path for a session's todos."""
        return self.todo_dir / f"{to_safe_filename(session_name)}.json"

    def save_todos(self, session_name: str) -> None:
        """Save todos to disk for a session.

        A write that fails is raised rather than swallowed: the tool answers the
        model with the failure, and a warning printed under a successful tool
        result tells the model the list is safe when it is not.
        """
        if session_name not in self._todos:
            return

        todo_file = self.get_todo_file(session_name)
        todo_file.parent.mkdir(parents=True, exist_ok=True)
        with open(todo_file, "w", encoding="utf-8") as f:
            json.dump(self._todos[session_name], f, indent=2)

    @staticmethod
    def _compute_stats(new_todos: list[TodoEntry]) -> TodoStats:
        return {
            "total": len(new_todos),
            "completed": sum(1 for t in new_todos if t["status"] == "completed"),
            "in_progress": sum(1 for t in new_todos if t["status"] == "in_progress"),
            "pending": sum(1 for t in new_todos if t["status"] == "pending"),
            "cancelled": sum(1 for t in new_todos if t["status"] == "cancelled"),
        }

    @staticmethod
    def _next_auto_id(
        index: int, existing: dict[str, TodoEntry], used: set[str]
    ) -> str:
        """Smallest id from `index + 1` upward in neither `existing` nor `used`."""
        candidate = index + 1
        while str(candidate) in existing or str(candidate) in used:
            candidate += 1
        return str(candidate)

    @staticmethod
    def _create_todo_entry(
        todo: TodoInput,
        todo_id: str,
        existing: dict[str, TodoEntry] | None,
        replace: bool,
        now: str,
    ) -> TodoEntry:
        """Build a single todo entry, merging with existing if not replacing."""
        if existing and todo_id in existing and not replace:
            existing[todo_id].update(
                {
                    "content": todo.get("content", existing[todo_id]["content"]),
                    "status": todo.get("status", existing[todo_id]["status"]),
                }
            )
            return existing[todo_id]
        return {
            "id": todo_id,
            "content": todo.get("content", ""),
            "status": todo.get("status", "pending"),
            "created_at": now,
        }

    @staticmethod
    def _sort_key(t: TodoEntry) -> tuple[int, int | str]:
        try:
            return (0, int(t["id"]))
        except (ValueError, TypeError):
            return (1, t["id"])


todo_manager = TodoManager()


# Plain-text status markers for the model-facing tool results.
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
    """
    session_name = session or get_current_tool_session()

    error = _validate_todo_keys(todos)
    if error:
        return error

    # `_validate_todo_keys` rejected every unknown key, so what is left is a
    # `TodoInput`: content, status, and an optional id.
    try:
        result = todo_manager.write_todos(
            session_name, cast("list[TodoInput]", todos), replace
        )
    except OSError as e:
        return _unwritable(e)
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

    _broadcast_todo_progress(
        result,
        change_description=f"📋 Todo list {'updated' if replace else 'merged'} ({len(todos)} items)",
    )
    return "\n".join(lines)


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
        f"[{session_name}] Progress: {result['completed']}/{result['total']} done, {result['in_progress']} in progress, {result['pending']} pending"
    ]
    lines.append(
        f"Updated: {result.get('updated_at', result.get('created_at', 'N/A'))}"
    )
    for todo in result.get("todos", []):
        status_char = _STATUS_CHARS.get(todo["status"], "[?]")
        lines.append(
            f"  {status_char} [{todo['id']}] {todo['content']} -> {todo['status']}"
        )

    if result["total"] > 0:
        progress = (result["completed"] / result["total"]) * 100
        lines.append(f"\nProgress: {progress:.0f}%")

    return "\n".join(lines)


write_todos.__name__ = "TodoWrite"
get_todos.__name__ = "TodoRead"
tag(write_todos, Capability.META)
tag(get_todos, Capability.META)


def create_plan_tools() -> list:
    """Return the planning tools (TodoWrite subsumes status changes and clearing)."""
    return [write_todos, get_todos]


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


def _broadcast_todo_progress(
    todo_data: TodoDocument,
    change_description: str = "",
) -> None:
    """Push the todo list, headed by ``change_description``, to the active UI."""
    text = _render_todo_progress(todo_data, change_description)
    ui = get_current_ui()
    if ui is not None:
        # Leading "\n  " matches other mid-turn status lines (`web.py::_notify`).
        ui.append_to_output(f"\n  {text}", kind="todo_progress")


def _unwritable(error: OSError) -> str:
    """The list could not be persisted: say so, and keep it in memory.

    A tool that raises takes the turn with it, and a home directory that cannot
    be resolved or a file that cannot be written is not a reason to lose an
    answer that was already composed. The cache still holds what the model
    wrote, so the list stays readable for this session; nothing reached the
    disk, and the model must not believe otherwise.
    """
    return (
        f"[SYSTEM SUGGESTION]: the todo store could not be written ({error}). "
        "Nothing was saved, and the list will be lost when this session ends. "
        "Do not retry: report it to the user and carry on with the list you have."
    )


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
