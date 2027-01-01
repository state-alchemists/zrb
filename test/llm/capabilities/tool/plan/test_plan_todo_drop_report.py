"""The drop report: a write that removes tasks names them, and a rewrite that is
not a removal stays quiet."""

from typing import get_type_hints

import pytest

from zrb.llm.capabilities.tool.plan import TodoManager, get_todos, write_todos
from zrb.llm.capabilities.tool.plan.todo import _dropped_tasks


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

    @pytest.mark.asyncio
    async def test_deleting_the_first_auto_task_names_that_task(self):
        await write_todos(
            [{"content": "A"}, {"content": "B"}, {"content": "C"}], session="first"
        )

        # Auto ids are positional, so this write hands `B` the id `A` held.
        result = await write_todos(
            [{"content": "B"}, {"content": "C"}], session="first"
        )

        assert "[1] A (pending)" in result
        assert "B (pending)" not in result

    @pytest.mark.asyncio
    async def test_a_rewritten_auto_numbered_plan_reports_its_old_words(self):
        await write_todos(
            [{"content": "A"}, {"content": "B"}, {"content": "C"}], session="rewordauto"
        )

        # `B` and `C` keep their words, so they are kept. `A`'s words are gone
        # and its number proves nothing: a store number is a position.
        result = await write_todos(
            [{"content": "B"}, {"content": "Z"}, {"content": "C"}], session="rewordauto"
        )

        assert "[1] A (pending)" in result
        assert "B (pending)" not in result
        assert "C (pending)" not in result

    @pytest.mark.asyncio
    async def test_a_written_numeric_id_is_not_taken_for_an_auto_one(self):
        await write_todos(
            [{"id": "1", "content": "A"}, {"id": "2", "content": "B"}],
            session="numeric",
        )

        # Task 1 keeps its number and takes new words; task 2 is gone. The
        # number is the caller's, so it settles the match by itself.
        result = await write_todos([{"id": "1", "content": "B"}], session="numeric")

        assert "[2] B (pending)" in result
        assert "A (pending)" not in result


def test_a_legacy_entry_is_taken_as_written_not_as_numbered():
    """A file from before `auto_id` existed has no record, so its id is trusted.

    The alternative is guessing from the digits, and that is what named the
    wrong task twice: a caller may number its own tasks, and a number the store
    wrote looks the same once the file is on disk.
    """
    before = [
        {"id": "1", "content": "Draft API", "status": "pending", "created_at": "a"},
        {"id": "b", "content": "Ship API", "status": "pending", "created_at": "a"},
    ]
    after = {
        "todos": [
            {
                "id": "1",
                "content": "Ship API",
                "status": "pending",
                "created_at": "b",
            }
        ]
    }

    assert [todo["id"] for todo in _dropped_tasks(before, after, set())] == ["b"]

    @pytest.mark.asyncio
    async def test_a_task_sent_without_an_id_is_given_one_and_told(self):
        result = await write_todos([{"content": "A"}], session="assign")

        assert "Ids this write assigned" in result
        assert "Send them back with the same task" in result

    @pytest.mark.asyncio
    async def test_a_write_that_supplies_every_id_has_no_such_note(self):
        result = await write_todos([{"id": "a", "content": "A"}], session="noassign")

        assert "Ids this write assigned" not in result

    @pytest.mark.asyncio
    async def test_a_returned_id_keeps_a_task_through_a_reword(self):
        """The write asks for its ids back; a returned id must then mean kept."""
        await write_todos([{"content": "Draft API"}], session="reword")
        result = await write_todos(
            [{"id": "1", "content": "Implement API draft"}], session="reword"
        )

        assert "no longer holds them" not in result

    @pytest.mark.asyncio
    async def test_a_caller_id_that_vanished_is_reported_even_when_the_words_survive(
        self,
    ):
        """Same words under a new id is still the removal of the old task."""
        await write_todos([{"id": "old", "content": "Ship API"}], session="reid")
        result = await write_todos(
            [{"id": "new", "content": "Ship API"}], session="reid"
        )

        assert "no longer holds them" in result
        assert "[old] Ship API" in result


def test_the_schema_tells_the_model_an_id_is_assigned_and_returned():
    """The description is what the model reads; it must match what the write does.

    This drifted once: the write assigned an id while the schema still said one
    was required, and nothing failed, because no test read the description.
    """
    hints = get_type_hints(write_todos, include_extras=True)
    description = hints["todos"].__metadata__[0].description

    assert "assigned when omitted and returned" in description
    assert "send it back with the same task" in description


@pytest.mark.asyncio
async def test_a_store_number_echoed_by_a_merge_stays_positional():
    """A merge re-sends the id the reply named; that echo is not identity.

    The caller is repeating what the store said, not naming the task itself, so
    the number stays recyclable and a later replace still reports what it dropped.
    """
    await write_todos([{"content": "A"}], session="echo")
    await write_todos([{"id": "1", "content": "A"}], replace=False, session="echo")
    result = await write_todos([{"content": "B"}], replace=True, session="echo")

    assert "no longer holds them" in result
    assert "[1] A" in result


@pytest.mark.asyncio
async def test_duplicate_supplied_id_is_reassigned_as_auto_id(tmp_path):
    manager = TodoManager()
    manager.todo_dir = tmp_path
    manager.todos = {}

    result = await write_todos(
        [
            {"id": "dup", "content": "First"},
            {"id": "dup", "content": "Second"},
        ],
        session="dup-id",
    )

    stored = manager.get_todos("dup-id")
    assert stored is not None
    by_content = {t["content"]: t for t in stored["todos"]}
    assert by_content["First"]["id"] == "dup"
    assert by_content["First"].get("auto_id") is False
    assert by_content["Second"]["id"] != "dup"
    assert by_content["Second"].get("auto_id") is True
    assert "Ids this write assigned" in result
    assert f"[{by_content['Second']['id']}] Second" in result
    assert "[dup] First" not in result.split("Ids this write assigned", 1)[1]


@pytest.mark.asyncio
async def test_non_string_supplied_id_is_coerced_to_str(tmp_path):
    manager = TodoManager()
    manager.todo_dir = tmp_path
    manager.todos = {}

    result = await write_todos(
        [{"id": 1, "content": "One"}, {"id": 2, "content": "Two"}],
        session="int-id",
    )
    assert "Ids this write assigned" not in result
    stored = manager.get_todos("int-id")
    assert stored is not None
    assert [t["id"] for t in stored["todos"]] == ["1", "2"]
    assert all(isinstance(t["id"], str) for t in stored["todos"])

    merged = await write_todos(
        [{"id": 1, "content": "One updated", "status": "completed"}],
        replace=False,
        session="int-id",
    )
    assert "One updated" in merged
    assert manager.get_todos("int-id")["total"] == 2


@pytest.mark.asyncio
async def test_two_pass_drop_check_prevents_auto_item_from_stealing_exact_id(tmp_path):
    manager = TodoManager()
    manager.todo_dir = tmp_path
    manager.todos = {}

    await write_todos(
        [{"content": "Fix bug"}, {"id": "keep", "content": "Fix bug"}],
        session="twopass",
    )
    result = await write_todos(
        [{"id": "keep", "content": "Fix bug"}, {"content": "Fix bug"}],
        session="twopass",
    )
    assert "no longer holds them" not in result


@pytest.mark.asyncio
async def test_merge_does_not_re_report_previously_assigned_auto_ids(tmp_path):
    manager = TodoManager()
    manager.todo_dir = tmp_path
    manager.todos = {}

    first = await write_todos([{"content": "Initial task"}], session="merge-note")
    assert "Ids this write assigned" in first

    second = await write_todos(
        [{"id": "explicit", "content": "Added task"}],
        replace=False,
        session="merge-note",
    )
    assert "Ids this write assigned" not in second
