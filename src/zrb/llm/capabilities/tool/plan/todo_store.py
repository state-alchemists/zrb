"""The todo store: each session's list, held in memory and persisted at
``~/.zrb/todos/{session_name}.json``."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import NotRequired, TypedDict

from zrb.context.any_context import zrb_print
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
    # True when the store numbered this entry itself. A number the caller wrote
    # is an id like any other: it survives a write, so the matcher may trust it.
    auto_id: NotRequired[bool]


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

    This module sits on a chat module's import path, and an import must not
    touch the filesystem or fail when the home directory cannot be determined,
    so the directory is resolved on first use; this is what a caller sees when
    that resolution fails.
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
        result, _ = self.write_todos_with_assigned(session_name, todos, replace)
        return result

    def write_todos_with_assigned(
        self,
        session_name: str,
        todos: list[TodoInput],
        replace: bool = True,
    ) -> tuple[TodoDocument, set[str]]:
        """Write todos for a session and return `(document, ids_assigned_this_write)`."""
        now = datetime.now().isoformat()
        existing = self.get_todos(session_name) if not replace else None
        existing_todos = (
            {str(t["id"]): t for t in existing.get("todos", [])} if existing else {}
        )

        new_todos, assigned_ids = self._merge_todo_entries(
            todos, existing_todos, replace, now
        )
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
        return result, assigned_ids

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

    def _merge_todo_entries(
        self,
        todos: list[TodoInput],
        existing_todos: dict[str, TodoEntry],
        replace: bool,
        now: str,
    ) -> tuple[list[TodoEntry], set[str]]:
        new_todos: list[TodoEntry] = []
        used_ids: set[str] = set()
        assigned_ids: set[str] = set()
        for i, todo in enumerate(todos):
            raw_id = todo.get("id")
            supplied = "" if raw_id is None else str(raw_id)
            todo_id = supplied
            if not todo_id or todo_id in used_ids:
                todo_id = self._next_auto_id(i, existing_todos, used_ids)
            is_assigned = todo_id != supplied
            if is_assigned:
                assigned_ids.add(todo_id)
            used_ids.add(todo_id)
            new_todos.append(
                self._create_todo_entry(
                    todo, todo_id, existing_todos, replace, now, auto_id=is_assigned
                )
            )
        if not replace and existing_todos:
            seen = {t["id"] for t in new_todos}
            new_todos.extend(t for tid, t in existing_todos.items() if tid not in seen)
        return new_todos, assigned_ids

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
        auto_id: bool,
    ) -> TodoEntry:
        """Build a single todo entry, merging with existing if not replacing."""
        if existing and todo_id in existing and not replace:
            # Provenance survives a merge. A caller that re-sends the id the
            # reply named is echoing the store, not taking over naming: letting
            # the write's own `auto_id` land here would turn a recycled number
            # into stable identity, and a later replace would trust it.
            existing[todo_id].update(
                {
                    "content": todo.get("content", existing[todo_id]["content"]),
                    "status": todo.get("status", existing[todo_id]["status"]),
                    "auto_id": existing[todo_id].get("auto_id", False),
                }
            )
            return existing[todo_id]
        return {
            "id": todo_id,
            "content": todo.get("content", ""),
            "status": todo.get("status", "pending"),
            "created_at": now,
            "auto_id": auto_id,
        }

    @staticmethod
    def _sort_key(t: TodoEntry) -> tuple[int, int | str]:
        try:
            return (0, int(t["id"]))
        except (ValueError, TypeError):
            return (1, t["id"])


todo_manager = TodoManager()
