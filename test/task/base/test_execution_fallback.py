"""Fallbacks: the tasks a task runs when it fails permanently.

A fallback hangs off one parent's edge to it, and two parents may name the same
fallback. So "this parent will not need it" is a fact about the edge, never
about the fallback's own status — otherwise the healthy parent's completion
writes off the rollback the failing parent is about to run.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from zrb.context.shared_context import SharedContext
from zrb.session.any_session import AnySession
from zrb.session.session import Session
from zrb.task.base.base_task import BaseTask
from zrb.task.base.execution import BaseTaskExecution


@pytest.mark.asyncio
async def test_execute_fallbacks():
    f1 = BaseTask(name="f1")
    f1.exec_chain = AsyncMock(return_value=None)

    task = BaseTask(name="task", fallback=[f1])
    execution = BaseTaskExecution(task)
    session = MagicMock(spec=AnySession)
    await execution.execute_fallbacks(session)
    assert f1.exec_chain.called


def test_skip_fallbacks_writes_off_its_edge_and_not_the_fallback():
    """A fallback this task skips keeps its own status: only this edge is refused.

    Another task naming the same fallback has not finished with it, so a shared
    status would write it off there too.
    """
    rollback = BaseTask(name="rollback")
    task = BaseTask(name="task", fallback=[rollback])
    session = Session(shared_ctx=SharedContext())
    for registered in (task, rollback):
        session.register_task(registered)

    BaseTaskExecution(task).skip_fallbacks(session)

    assert not session.get_task_status(rollback).is_skipped
    assert not session.is_needed_from(rollback, task)


@pytest.mark.asyncio
async def test_a_task_written_off_as_a_fallback_is_not_run_as_a_successor():
    """The write-off is consulted on the parent that made it, not graph-wide."""
    called_tasks = []

    def make_action(name):
        def action(ctx):
            called_tasks.append(name)

        return action

    rollback = BaseTask(name="rollback", action=make_action("rollback"))
    main = BaseTask(
        name="main",
        action=make_action("main"),
        successor=[rollback],
        fallback=[rollback],
    )

    session = Session(shared_ctx=SharedContext())
    await main.exec_chain(session)

    assert called_tasks == ["main"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failing_first", [True, False], ids=["failing-first", "healthy-first"]
)
async def test_a_fallback_shared_by_two_tasks_runs_for_the_one_that_fails(
    failing_first,
):
    """Two tasks naming one rollback as their fallback get it when either fails.

    A task that succeeds needs no fallback of its own, and that is a fact about
    its edge to the rollback, not about the rollback: the other parent still
    needs it. Written into the rollback's session-wide status instead, the
    write-off lands on the task the failing parent was about to run, so the
    rollback only happens to work when the failing task finishes first.
    """
    called_tasks = []

    def make_action(name):
        def action(ctx):
            called_tasks.append(name)

        return action

    def failing_action(ctx):
        raise ValueError("action failed")

    rollback = BaseTask(name="rollback", action=make_action("rollback"))
    healthy = BaseTask(
        name="healthy", action=make_action("healthy"), fallback=[rollback]
    )
    failing = BaseTask(
        name="failing", action=failing_action, retries=0, fallback=[rollback]
    )

    session = Session(shared_ctx=SharedContext())
    if failing_first:
        with pytest.raises(ValueError, match="action failed"):
            await failing.exec_chain(session)
        await healthy.exec_chain(session)
    else:
        await healthy.exec_chain(session)
        with pytest.raises(ValueError, match="action failed"):
            await failing.exec_chain(session)

    assert called_tasks.count("rollback") == 1
