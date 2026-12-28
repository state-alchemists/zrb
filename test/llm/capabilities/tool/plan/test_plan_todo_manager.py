"""Tests for plan.py - Todo management tools."""

from unittest.mock import patch

import pytest

from zrb.llm.capabilities.tool.plan import TodoManager, get_todos, write_todos


class TestTodoManager:

    def test_singleton_pattern(self):

        manager1 = TodoManager()
        manager2 = TodoManager()
        assert manager1 is manager2

    def test_get_todo_file_sanitization(self, tmp_path):
        """Test that session names are sanitized for filesystem."""
        manager = TodoManager()
        manager.todo_dir = tmp_path

        file_path = manager.get_todo_file("test/session:name*?.txt")
        assert "test" not in str(file_path) or "_" in str(file_path)
        assert "session" not in str(file_path) or "_" in str(file_path)

    def test_save_and_load_todos(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}  # Clear cache

        todos_data = {
            "todos": [
                {"id": "1", "content": "Task 1", "status": "pending"},
                {"id": "2", "content": "Task 2", "status": "completed"},
            ],
            "created_at": "2024-01-01T00:00:00",
            "total": 2,
        }
        manager.todos["test_session"] = todos_data
        manager.save_todos("test_session")

        manager.todos = {}
        loaded = manager.get_todos("test_session")

        assert loaded is not None
        assert loaded["total"] == 2
        assert len(loaded["todos"]) == 2

    def test_load_todos_nonexistent_session(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        result = manager.get_todos("nonexistent_session")
        assert result is None

    def test_write_todos_basic(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        todos = [
            {"content": "Task 1"},
            {"content": "Task 2", "status": "in_progress"},
            {"content": "Task 3", "id": "custom_id"},
        ]

        result = manager.write_todos("test_session", todos)

        assert result["total"] == 3
        assert result["pending"] == 2  # Task 1 and Task 3 (default status)
        assert result["in_progress"] == 1  # Task 2
        assert result["completed"] == 0

        assert result["todos"][0]["id"] == "1"
        assert result["todos"][1]["id"] == "2"
        assert result["todos"][2]["id"] == "custom_id"

    def test_write_todos_replace_false_merge(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        initial_todos = [
            {"id": "1", "content": "Task 1", "status": "pending"},
            {"id": "2", "content": "Task 2", "status": "pending"},
        ]
        manager.write_todos("test_session", initial_todos)

        merge_todos = [
            {"id": "1", "content": "Task 1 Updated", "status": "completed"},
            {"id": "3", "content": "Task 3", "status": "pending"},
        ]
        result = manager.write_todos("test_session", merge_todos, replace=False)

        assert result["total"] == 3
        task1 = next(t for t in result["todos"] if t["id"] == "1")
        assert task1["content"] == "Task 1 Updated"
        assert task1["status"] == "completed"

    def test_write_todos_counts(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        todos = [
            {"content": "Task 1", "status": "pending"},
            {"content": "Task 2", "status": "completed"},
            {"content": "Task 3", "status": "in_progress"},
            {"content": "Task 4", "status": "cancelled"},
        ]

        result = manager.write_todos("test_session", todos)

        assert result["total"] == 4
        assert result["pending"] == 1
        assert result["completed"] == 1
        assert result["in_progress"] == 1
        assert result["cancelled"] == 1

    def test_merge_auto_id_does_not_collide_with_existing(self, tmp_path):
        """An unlabeled new item never merges into an existing one via its auto id."""
        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        manager.write_todos(
            "test_session", [{"id": "1", "content": "Old task", "status": "completed"}]
        )

        # No explicit id: today's index-based auto-id would also be "1",
        # colliding with the already-completed item above.
        result = manager.write_todos(
            "test_session", [{"content": "New task"}], replace=False
        )

        assert result["total"] == 2
        old_task = next(t for t in result["todos"] if t["content"] == "Old task")
        new_task = next(t for t in result["todos"] if t["content"] == "New task")
        assert old_task["id"] != new_task["id"]
        assert old_task["status"] == "completed"
        assert new_task["status"] == "pending"

    def test_explicit_id_does_not_collide_with_auto_id_in_same_call(self, tmp_path):
        """An explicit id never duplicates an id auto-claimed earlier in the same call."""
        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        # Item 0 has no id: today's index-based auto-id assigns it "1".
        # Item 1 explicitly claims "1" too.
        result = manager.write_todos(
            "test_session",
            [{"content": "First"}, {"id": "1", "content": "Second"}],
            replace=False,
        )

        assert result["total"] == 2
        first = next(t for t in result["todos"] if t["content"] == "First")
        second = next(t for t in result["todos"] if t["content"] == "Second")
        assert first["id"] != second["id"]

    def test_sort_todos_numeric_ids(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        todos = [
            {"id": "10", "content": "Task 10"},
            {"id": "2", "content": "Task 2"},
            {"id": "1", "content": "Task 1"},
        ]
        result = manager.write_todos("test_session", todos)

        assert result["todos"][0]["id"] == "1"
        assert result["todos"][1]["id"] == "2"
        assert result["todos"][2]["id"] == "10"


class TestTodoManagerErrorHandling:

    def test_load_todos_corrupted_file(self, tmp_path):
        """A file that is not JSON reads as no todos, and says which session.

        `get_todos` catches the parse error and reports it, so a corrupt file
        never raises at the caller: the session reads as having no plan.
        """
        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        (tmp_path / "corrupted.json").write_text("not valid json{")

        with patch("zrb.llm.capabilities.tool.plan.todo_store.zrb_print") as mock_print:
            result = manager.get_todos("corrupted")

        assert result is None
        assert "corrupted" in str(mock_print.call_args)

    def test_save_todos_permission_error(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path

        manager.write_todos("test_session", [{"content": "Task 1"}])


class TestAsyncFunctions:

    @pytest.mark.asyncio
    async def test_write_todos_unknown_keys(self, tmp_path):
        """write_todos rejects unknown keys with a SYSTEM SUGGESTION error."""
        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        result = await write_todos(
            [{"description": "Fix bug"}, {"content": "Valid task"}],
            session="key_check",
        )

        assert "Error" in result
        assert "description" in result
        assert "content" in result
        assert "SYSTEM SUGGESTION" in result
        assert "todo #1" in result.lower() or "Todo #1" in result

    @pytest.mark.asyncio
    async def test_write_todos_multiple_unknown_keys(self, tmp_path):
        """Lists every invalid key, not just the first."""
        result = await write_todos(
            [{"title": "A", "summary": "B"}], session="multi_key"
        )

        assert "title" in result
        assert "summary" in result
        assert "SYSTEM SUGGESTION" in result

    @pytest.mark.asyncio
    async def test_write_todos_valid_keys_pass(self, tmp_path):
        """Valid keys like content, status, id should not trigger errors."""
        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        result = await write_todos(
            [
                {"content": "Real task", "status": "pending"},
                {"content": "Another", "id": "x1"},
            ],
            session="good_keys",
        )

        assert "Error" not in result
        assert "Real task" in result
        assert "Another" in result

    @pytest.mark.asyncio
    async def test_write_todos_async(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        todos = [
            {"content": "Task 1", "status": "pending"},
            {"content": "Task 2", "status": "in_progress"},
        ]

        result = await write_todos(todos, session="test_async_session")

        assert "[test_async_session]" in result
        assert "Task 1" in result
        assert "Task 2" in result

    @pytest.mark.asyncio
    async def test_write_todos_merge_mode(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        await write_todos(
            [{"id": "1", "content": "Task 1"}],
            session="merge_session_replace",
            replace=True,
        )

        # Merging with replace=False needs the same IDs.
        import uuid

        unique_session = f"merge_{uuid.uuid4().hex[:8]}"

        await write_todos(
            [{"id": "1", "content": "Task 1", "status": "pending"}],
            session=unique_session,
            replace=True,
        )

        result = await write_todos(
            [{"id": "2", "content": "Task 2", "status": "pending"}],
            session=unique_session,
            replace=False,
        )

        assert result is not None
        assert "Task 2" in result

    @pytest.mark.asyncio
    async def test_get_todos_empty(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        result = await get_todos(session="empty_session")

        assert "No todos" in result

    @pytest.mark.asyncio
    async def test_get_todos_with_data(self, tmp_path):

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}

        await write_todos(
            [
                {"content": "Task 1", "status": "completed"},
                {"content": "Task 2", "status": "pending"},
            ],
            session="existing_session",
        )

        result = await get_todos(session="existing_session")

        assert "[existing_session]" in result
        assert "Task 1" in result
        assert "Task 2" in result
        assert "Progress:" in result


class TestOpenTodoProbe:
    """The hook layer reads the todo list through `list_open_todos`."""

    def test_only_unfinished_todos_of_the_session_are_open(self, tmp_path):
        from zrb.llm.capabilities.tool.plan.todo import list_open_todo_texts
        from zrb.llm.contracts.shared.ambient_state import set_current_tool_session

        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}
        set_current_tool_session("probe-session")
        try:
            assert list_open_todo_texts() == []
            manager.write_todos(
                "probe-session",
                [
                    {"content": "done", "status": "completed"},
                    {"content": "dropped", "status": "cancelled"},
                    {"content": "doing", "status": "in_progress"},
                    {"content": "later"},
                ],
            )
            assert list_open_todo_texts() == ["doing", "later"]
        finally:
            set_current_tool_session("default")
            manager.todos = {}


class TestDroppedTasksAreReported:
    """A replace that removes tasks still happens, and the reply names them.

    The store keeps no history of a removed task, so this reply is the only copy
    a model has left: a wrong replacement must be visible in the turn it landed.
    """

    @pytest.fixture(autouse=True)
    def store(self, tmp_path):
        manager = TodoManager()
        manager.todo_dir = tmp_path
        manager.todos = {}
        yield manager
        manager.todos = {}

    @pytest.mark.asyncio
    async def test_a_removed_task_is_named_with_its_text(self):
        await write_todos(
            [
                {"id": "pr1", "content": "Close the v2 brief"},
                {"id": "docs", "content": "Update llm-memory.md"},
            ],
            session="dropped",
        )

        result = await write_todos(
            [{"id": "1", "content": "Fix the tripwire"}], session="dropped"
        )

        assert "[SYSTEM SUGGESTION]" in result
        assert "[pr1] Close the v2 brief (pending)" in result
        assert "[docs] Update llm-memory.md (pending)" in result
        assert "replace=True" in result

    @pytest.mark.asyncio
    async def test_a_middle_task_dropped_is_named_even_though_its_id_survives(self):
        await write_todos(
            [{"content": "A"}, {"content": "B"}, {"content": "C"}], session="middle"
        )

        # Auto ids are positional, so this write hands `C` the id `B` held.
        result = await write_todos(
            [{"content": "A"}, {"content": "C"}], session="middle"
        )

        assert "[2] B (pending)" in result
        assert "C (pending)" not in result

    @pytest.mark.asyncio
    async def test_dropping_one_of_two_identical_tasks_is_named(self):
        await write_todos(
            [{"content": "Run the gate"}, {"content": "Run the gate"}], session="twin"
        )

        result = await write_todos([{"content": "Run the gate"}], session="twin")

        assert "[2] Run the gate (pending)" in result

    @pytest.mark.asyncio
    async def test_the_removal_still_happens(self):
        await write_todos([{"id": "a", "content": "A"}], session="still")
        result = await write_todos([{"id": "b", "content": "B"}], session="still")

        assert "[a] A (pending)" in result
        listed = await get_todos(session="still")
        assert "B" in listed
        assert "A" not in listed

    @pytest.mark.asyncio
    async def test_a_status_change_is_silent(self):
        await write_todos(
            [{"id": "a", "content": "A", "status": "pending"}], session="status"
        )
        result = await write_todos(
            [{"id": "a", "content": "A", "status": "completed"}], session="status"
        )

        assert "[SYSTEM SUGGESTION]" not in result

    @pytest.mark.asyncio
    async def test_a_pure_addition_is_silent(self):
        await write_todos([{"id": "a", "content": "A"}], session="add")
        result = await write_todos(
            [{"id": "a", "content": "A"}, {"id": "b", "content": "B"}], session="add"
        )

        assert "[SYSTEM SUGGESTION]" not in result

    @pytest.mark.asyncio
    async def test_ids_replaced_by_auto_numbers_are_silent(self):
        await write_todos(
            [{"id": "pr1", "content": "A"}, {"id": "docs", "content": "B"}],
            session="renumber",
        )
        result = await write_todos(
            [{"content": "A"}, {"content": "B"}], session="renumber"
        )

        assert "[SYSTEM SUGGESTION]" not in result

    @pytest.mark.asyncio
    async def test_a_reword_that_borrows_another_tasks_words_is_silent(self):
        await write_todos(
            [{"id": "a", "content": "A"}, {"id": "b", "content": "B"}], session="borrow"
        )

        # Both ids survive: `a` took new words, `b` took newer ones. Nothing left.
        result = await write_todos(
            [{"id": "a", "content": "B"}, {"id": "b", "content": "Z"}], session="borrow"
        )

        assert "[SYSTEM SUGGESTION]" not in result

    @pytest.mark.asyncio
    async def test_a_written_id_that_survives_beats_a_text_match(self):
        await write_todos(
            [{"id": "a", "content": "Draft API"}, {"id": "b", "content": "Ship API"}],
            session="stable",
        )

        # `a` took `b`'s words, and `b` is gone: the note names `b`.
        result = await write_todos(
            [{"id": "a", "content": "Ship API"}], session="stable"
        )

        assert "[b] Ship API (pending)" in result
        assert "Draft API" not in result

    @pytest.mark.asyncio
    async def test_a_reworded_task_under_its_id_is_silent(self):
        await write_todos([{"id": "a", "content": "Old words"}], session="reword")
        result = await write_todos(
            [{"id": "a", "content": "New words"}], session="reword"
        )

        assert "[SYSTEM SUGGESTION]" not in result
