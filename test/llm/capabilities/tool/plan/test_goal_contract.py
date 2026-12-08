"""The goal store and the three goal tools (`zrb/llm/capabilities/tool/goal.py`)."""

import json

import pytest

from zrb.llm.capabilities.tool.goal import (
    create_create_goal_tool,
    create_goal_tools,
    create_read_goal_tool,
    create_update_goal_tool,
    goal_line,
    goal_manager,
)
from zrb.llm.contracts.shared.ambient_state import set_current_tool_session


@pytest.fixture
def manager(tmp_path):
    """A goal store under *tmp_path*, so the home one is neither read nor written."""
    saved_dir, saved_goals = goal_manager.goal_dir, goal_manager.goals
    goal_manager.goal_dir, goal_manager.goals = tmp_path / "goals", {}
    set_current_tool_session("goal-test")
    yield goal_manager
    set_current_tool_session("default")
    goal_manager.goal_dir, goal_manager.goals = saved_dir, saved_goals


async def _create(
    manager, objective="Ship the parser fix", done_when="its tests pass", **kwargs
):
    tool = create_create_goal_tool(manager)
    return await tool(objective=objective, done_when=done_when, **kwargs)


async def _update(manager, status, reason=""):
    tool = create_update_goal_tool(manager)
    return await tool(status=status, reason=reason)


async def _read(manager):
    return await create_read_goal_tool(manager)()


def test_a_goal_round_trips_through_disk(manager):
    manager.create_goal("s1", "Ship it", "the tests pass", 4)
    manager.goals = {}

    reloaded = manager.get_goal("s1")

    assert reloaded is not None
    assert reloaded["objective"] == "Ship it"
    assert reloaded["done_when"] == "the tests pass"
    assert reloaded["status"] == "open"
    assert reloaded["max_rounds"] == 4
    assert reloaded["rounds_used"] == 0
    saved = json.loads(manager.get_goal_file("s1").read_text(encoding="utf-8"))
    assert saved["objective"] == "Ship it"


def test_an_unreadable_goal_file_is_ignored(manager):
    goal_file = manager.get_goal_file("s1")
    goal_file.parent.mkdir(parents=True)
    goal_file.write_text("{not json", encoding="utf-8")

    assert manager.get_goal("s1") is None


def test_a_goal_file_without_a_criterion_is_ignored(manager):
    goal_file = manager.get_goal_file("s1")
    goal_file.parent.mkdir(parents=True)
    goal_file.write_text(json.dumps({"objective": "Ship it"}), encoding="utf-8")

    assert manager.get_goal("s1") is None


@pytest.mark.asyncio
async def test_create_refuses_to_overwrite_an_open_goal(manager):
    await _create(manager, objective="First job")

    result = await _create(manager, objective="Second job")

    assert "already has an open goal" in result
    assert "UpdateGoal" in result
    assert manager.get_goal("goal-test")["objective"] == "First job"


@pytest.mark.asyncio
async def test_update_complete_closes_the_goal(manager):
    await _create(manager)

    result = await _update(manager, "complete")

    assert "Goal complete" in result
    assert manager.get_open_goal("goal-test") is None
    assert manager.get_goal("goal-test")["status"] == "complete"


@pytest.mark.asyncio
async def test_update_blocked_records_the_reason(manager):
    await _create(manager)

    result = await _update(manager, "blocked", reason="the upstream API returns 403")

    assert "Goal blocked" in result
    assert "the upstream API returns 403" in result
    assert manager.get_open_goal("goal-test") is None
    assert (
        manager.get_goal("goal-test")["blocked_reason"]
        == "the upstream API returns 403"
    )


@pytest.mark.asyncio
async def test_update_blocked_without_a_reason_is_refused(manager):
    await _create(manager)

    result = await _update(manager, "blocked")

    assert "needs a reason" in result
    assert manager.get_open_goal("goal-test") is not None


@pytest.mark.asyncio
async def test_resume_reopens_a_closed_goal_with_a_fresh_budget(manager):
    await _create(manager)
    manager.increment_rounds("goal-test")
    await _update(manager, "complete")

    result = await _update(manager, "resume")

    assert "open again" in result
    reopened = manager.get_open_goal("goal-test")
    assert reopened is not None
    assert reopened["rounds_used"] == 0


@pytest.mark.asyncio
async def test_resume_on_an_open_goal_is_refused(manager):
    await _create(manager)

    result = await _update(manager, "resume")

    assert "already open" in result


@pytest.mark.asyncio
async def test_update_with_no_goal_is_refused(manager):
    result = await _update(manager, "complete")

    assert "No goal" in result
    assert "CreateGoal" in result


@pytest.mark.asyncio
async def test_update_on_an_already_closed_goal_is_refused(manager):
    await _create(manager)
    await _update(manager, "complete")

    result = await _update(manager, "complete")

    assert "already complete" in result


@pytest.mark.asyncio
async def test_read_goal_with_no_goal(manager):
    result = await _read(manager)

    assert "No goal for session" in result
    assert "CreateGoal" in result


@pytest.mark.asyncio
async def test_read_goal_reports_rounds_used_and_remaining(manager):
    await _create(manager)
    manager.increment_rounds("goal-test")

    result = await _read(manager)

    assert "Rounds: 1/3 used, 2 remaining" in result
    assert "Done when: its tests pass" in result


@pytest.mark.asyncio
async def test_max_rounds_is_clamped_to_the_gate_budget(manager):
    await _create(manager, max_rounds=0)
    assert manager.get_goal("goal-test")["max_rounds"] == 1
    await _update(manager, "complete")

    await _create(manager, max_rounds=99)
    assert manager.get_goal("goal-test")["max_rounds"] == 8


def test_rounds_stop_at_the_budget(manager):
    manager.create_goal("s1", "Ship it", "the tests pass", 2)

    assert manager.increment_rounds("s1")["rounds_used"] == 1
    assert manager.increment_rounds("s1")["rounds_used"] == 2
    assert manager.increment_rounds("s1") is None
    assert goal_line("s1") == "- Goal (round 2/2): Ship it — done when: the tests pass"


def test_goal_line_names_the_round_and_the_criterion(manager):
    manager.create_goal("s1", "Ship the\nparser fix", "its tests pass", 3)

    assert goal_line("s1") == (
        "- Goal (round 1/3): Ship the parser fix — done when: its tests pass"
    )


def test_goal_line_is_empty_without_an_open_goal(manager):
    manager.create_goal("s1", "Ship it", "the tests pass")
    manager.update_goal("s1", "complete")

    assert goal_line("s1") == ""
    assert goal_line("nobody") == ""


def test_saving_a_session_without_a_goal_does_nothing(manager):
    manager.save_goal("missing")

    assert not manager.get_goal_file("missing").exists()


def test_a_goal_file_that_is_not_an_object_is_ignored(manager):
    goal_file = manager.get_goal_file("s1")
    goal_file.parent.mkdir(parents=True)
    goal_file.write_text("[]", encoding="utf-8")

    assert manager.get_goal("s1") is None


def test_a_goal_file_with_an_unknown_status_is_ignored(manager):
    goal_file = manager.get_goal_file("s1")
    goal_file.parent.mkdir(parents=True)
    goal_file.write_text(
        json.dumps({"objective": "x", "done_when": "y", "status": "paused"}),
        encoding="utf-8",
    )

    assert manager.get_goal("s1") is None


def test_update_without_a_goal_is_a_no_op(manager):
    assert manager.update_goal("s1", "complete") is None


def test_resume_on_an_open_goal_is_a_no_op(manager):
    manager.create_goal("s1", "Ship it", "the tests pass")

    assert manager.update_goal("s1", "resume") is None


def test_completing_a_closed_goal_is_a_no_op(manager):
    manager.create_goal("s1", "Ship it", "the tests pass")
    manager.update_goal("s1", "complete")

    assert manager.update_goal("s1", "complete") is None


@pytest.mark.asyncio
async def test_read_goal_reports_a_blocked_goal_and_its_reason(manager):
    await _create(manager)
    await _update(manager, "blocked", reason="the upstream API returns 403")

    result = await _read(manager)

    assert "No open goal" in result
    assert "blocked" in result
    assert "the upstream API returns 403" in result


@pytest.mark.asyncio
async def test_read_goal_names_a_completed_goal(manager):
    await _create(manager)
    await _update(manager, "complete")

    result = await _read(manager)

    assert "No open goal" in result
    assert "complete" in result


def test_the_three_goal_tools_are_named_for_the_model(manager):
    assert [tool.__name__ for tool in create_goal_tools(manager)] == [
        "CreateGoal",
        "UpdateGoal",
        "ReadGoal",
    ]


def test_sessions_that_sanitize_alike_keep_separate_goals(manager):
    """`to_safe_filename` is lossy; the digest is what keeps the two apart."""
    manager.create_goal("team/a", "Ship A", "A's tests pass")
    manager.create_goal("team?a", "Ship B", "B's tests pass")

    assert manager.get_goal_file("team/a") != manager.get_goal_file("team?a")
    manager.goals = {}

    assert manager.get_goal("team/a")["objective"] == "Ship A"
    assert manager.get_goal("team?a")["objective"] == "Ship B"


def test_one_session_name_maps_to_one_file(manager):
    manager.create_goal("team/a", "Ship A", "the tests pass")
    manager.create_goal(" team/a ", "Ship A again", "the tests pass")

    files = list(manager.goal_dir.glob("*.json"))

    assert len(files) == 1
    assert files[0] == manager.get_goal_file("team/a")
    assert manager.get_goal_file(" team/a ") == manager.get_goal_file("team/a")
    assert manager.get_goal("team/a")["objective"] == "Ship A again"


def test_an_empty_session_uses_the_tool_default(manager):
    manager.create_goal("", "Ship it", "the tests pass")

    assert manager.get_goal_file("") == manager.get_goal_file("default")
    assert manager.get_goal_file("   ") == manager.get_goal_file("default")
    assert manager.get_goal("  ")["objective"] == "Ship it"


def test_goal_line_reads_the_same_normalized_session(manager):
    manager.create_goal("default", "Ship it", "the tests pass")

    assert goal_line("   ") == "- Goal (round 1/3): Ship it — done when: the tests pass"
