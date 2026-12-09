"""The three goal tools as the model meets them: names, refusals, and their words.

`test_goal_store.py` beside this file covers the store these tools are written
on; this one covers what `CreateGoal`, `UpdateGoal` and `ReadGoal` answer.
"""

import pytest

from zrb.llm.capabilities.tool.goal import (
    create_create_goal_tool,
    create_goal_tools,
    create_read_goal_tool,
    create_update_goal_tool,
)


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


@pytest.mark.asyncio
async def test_create_refuses_to_overwrite_an_open_goal(manager):
    await _create(manager, objective="First job")

    result = await _create(manager, objective="Second job")

    assert "already has an open goal" in result
    assert "UpdateGoal" in result
    assert manager.get_goal("goal-test")["objective"] == "First job"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "objective, done_when",
    [
        ("   ", "its tests pass"),
        ("Ship it", "\n\t "),
        ("", "its tests pass"),
    ],
)
async def test_create_refuses_a_blank_objective_or_criterion(
    manager, objective, done_when
):
    """A goal with no criterion would hold the gate to nothing."""
    result = await _create(manager, objective=objective, done_when=done_when)

    assert "CreateGoal needs a non-empty objective and done_when" in result
    assert "Nothing was written" in result
    assert manager.get_goal("goal-test") is None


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


@pytest.mark.asyncio
async def test_a_write_reports_an_unresolvable_store(manager, monkeypatch, no_home):
    monkeypatch.setattr("pathlib.Path.home", no_home)
    manager.goal_dir = None

    result = await create_create_goal_tool(manager)(
        objective="Ship it", done_when="the tests pass"
    )

    assert "could not be written" in result
    assert "Nothing was written" in result
    assert manager.get_open_goal("goal-test") is None


@pytest.mark.asyncio
async def test_an_update_reports_an_unresolvable_store(manager, monkeypatch, no_home):
    manager.create_goal("goal-test", "Ship it", "the tests pass")
    monkeypatch.setattr("pathlib.Path.home", no_home)
    manager.goal_dir = None

    result = await create_update_goal_tool(manager)(status="complete")

    assert "could not be written" in result
    assert "Goal complete" not in result
