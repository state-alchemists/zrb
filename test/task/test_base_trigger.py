"""Tests for BaseTrigger class."""

from unittest.mock import MagicMock, Mock

import pytest

from zrb.callback.any_callback import AnyCallback
from zrb.context.shared_context import SharedContext
from zrb.session.session import Session
from zrb.task.base.base_task import BaseTask
from zrb.task.base_trigger import BaseTrigger
from zrb.util.cli.style import CYAN
from zrb.xcom.xcom import Xcom


class MockCallback(AnyCallback):
    """Mock callback for testing."""

    async def async_run(self, parent_session, session):
        return "callback_result"


def get_mock_session():
    """Create a mock session with shared context for testing."""
    shared_ctx = SharedContext(
        input={},
        args=[],
        env={},
        xcom={},
    )

    session = MagicMock(spec=Session)
    session.shared_ctx = shared_ctx
    session.defer_coro = Mock()
    session.root_group = MagicMock()

    return session


class TestBaseTriggerProperties:
    """Test BaseTrigger property methods."""

    def test_queue_name_default(self):
        """Test queue_name defaults to task name."""
        trigger = BaseTrigger(name="test_trigger")
        assert trigger.queue_name == "test_trigger"

    def test_queue_name_custom(self):
        """Test queue_name with custom value."""
        trigger = BaseTrigger(name="test_trigger", queue_name="custom_queue")
        assert trigger.queue_name == "custom_queue"

    def test_readiness_checks_default(self):
        """Test readiness_checks returns default BaseTask when none provided."""
        trigger = BaseTrigger(name="test_trigger")
        checks = trigger.readiness_checks
        assert len(checks) == 1
        assert isinstance(checks[0], BaseTask)
        assert checks[0].name == "test_trigger-check"

    def test_readiness_checks_default_is_memoized(self):
        """Default readiness check is the same object across reads."""
        trigger = BaseTrigger(name="test_trigger")
        first = trigger.readiness_checks
        second = trigger.readiness_checks
        assert first[0] is second[0]

    def test_readiness_checks_with_provided(self):
        """Test readiness_checks returns provided checks."""
        check_task = BaseTask(name="check_task")
        trigger = BaseTrigger(name="test_trigger", readiness_check=check_task)
        checks = trigger.readiness_checks
        assert checks == [check_task]

    def test_callbacks_single(self):
        """Test callbacks property with single callback."""
        callback = MockCallback()
        trigger = BaseTrigger(name="test_trigger", callback=callback)
        assert trigger.callbacks == [callback]

    def test_callbacks_list(self):
        """Test callbacks property with list of callbacks."""
        callback1 = MockCallback()
        callback2 = MockCallback()
        trigger = BaseTrigger(name="test_trigger", callback=[callback1, callback2])
        assert trigger.callbacks == [callback1, callback2]

    def test_callbacks_empty(self):
        """Test callbacks property with no callbacks."""
        trigger = BaseTrigger(name="test_trigger")
        assert trigger.callbacks == []


class TestBaseTriggerXCom:
    """Test BaseTrigger XCom methods using public API."""

    def test_push_exchange_xcom_creates_xcom(self):
        """Test push_exchange_xcom creates XCom queue if not exists."""
        trigger = BaseTrigger(name="test_trigger", queue_name="my_queue")
        session = get_mock_session()

        trigger.push_exchange_xcom(session, "test_data")

        assert "my_queue" in session.shared_ctx.xcom

    def test_push_exchange_xcom(self):
        """Test push_exchange_xcom pushes data to XCom."""
        trigger = BaseTrigger(name="test_trigger", queue_name="my_queue")
        session = get_mock_session()

        trigger.push_exchange_xcom(session, "test_data")

        xcom = session.shared_ctx.xcom["my_queue"]
        data = xcom.pop()
        assert data == "test_data"

    def test_pop_exchange_xcom(self):
        """Test pop_exchange_xcom pops data from XCom."""
        trigger = BaseTrigger(name="test_trigger", queue_name="my_queue")
        session = get_mock_session()
        session.shared_ctx.xcom["my_queue"] = Xcom()
        session.shared_ctx.xcom["my_queue"].push("data_to_pop")

        data = trigger.pop_exchange_xcom(session)
        assert data == "data_to_pop"

    def test_push_and_pop_exchange_xcom(self):
        """Test push and pop work together."""
        trigger = BaseTrigger(name="test_trigger", queue_name="test_queue")
        session = get_mock_session()

        # Push multiple items
        trigger.push_exchange_xcom(session, "first")
        trigger.push_exchange_xcom(session, "second")

        # Pop should return in FIFO order (XCom is a queue)
        assert trigger.pop_exchange_xcom(session) == "first"
        assert trigger.pop_exchange_xcom(session) == "second"

    def test_push_with_custom_queue_name(self):
        """Test push_exchange_xcom with custom queue name."""
        trigger = BaseTrigger(name="test_trigger", queue_name="custom_queue")
        session = get_mock_session()

        trigger.push_exchange_xcom(session, "test_data")

        assert "custom_queue" in session.shared_ctx.xcom
        data = trigger.pop_exchange_xcom(session)
        assert data == "test_data"

    def test_push_then_pop_multiple_values(self):
        """Test multiple push and pop operations via public API."""
        trigger = BaseTrigger(name="test_trigger", queue_name="test_queue")
        session = get_mock_session()

        # Push multiple values
        for i in range(3):
            trigger.push_exchange_xcom(session, f"value_{i}")

        # Pop should return in FIFO order
        for i in range(3):
            assert trigger.pop_exchange_xcom(session) == f"value_{i}"


class RecordingCallback(AnyCallback):
    """Records the xcom payload it receives from its own session."""

    def __init__(self, name: str, sink: list, queue_name: str = "test_trigger"):
        self.name = name
        self.sink = sink
        self.queue_name = queue_name

    async def async_run(self, parent_session, session):
        data = session.shared_ctx.xcom[self.queue_name]
        self.sink.append((self.name, list(data)))
        return "ok"


@pytest.mark.asyncio
async def test_push_to_exchange_triggers_callbacks_with_data():
    """A push onto the exchange queue fans the popped value out to every
    callback, each in its own session seeded with that single-item queue."""
    sink: list = []
    callback_a = RecordingCallback("a", sink)
    callback_b = RecordingCallback("b", sink)
    # No explicit queue_name: it defaults to the task name, which is also the
    # key the executor pushes the action result under.
    trigger = BaseTrigger(
        name="test_trigger",
        action=lambda ctx: "payload",
        callback=[callback_a, callback_b],
    )
    shared_ctx = SharedContext(input={})
    session = Session(shared_ctx=shared_ctx, state_logger=MagicMock())

    await trigger.exec_root_tasks(session)
    await session.wait_deferred()

    assert sorted(name for name, _ in sink) == ["a", "b"]
    for _, items in sink:
        assert items == ["payload"]


@pytest.mark.asyncio
async def test_callback_failure_surfaces_from_fanout():
    """The fan-out is fail-fast: a broken callback propagates instead of being
    masked by return_exceptions."""

    class BrokenCallback(AnyCallback):
        async def async_run(self, parent_session, session):
            raise RuntimeError("callback exploded")

    trigger = BaseTrigger(
        name="test_trigger",
        action=lambda ctx: "payload",
        callback=BrokenCallback(),
    )
    shared_ctx = SharedContext(input={})
    session = Session(shared_ctx=shared_ctx, state_logger=MagicMock())

    # exec_root_tasks waits for the deferred callback internally, so the
    # failure surfaces from that call.
    with pytest.raises(RuntimeError, match="callback exploded"):
        await trigger.exec_root_tasks(session)


@pytest.mark.asyncio
async def test_a_trigger_used_as_an_upstream_registers_its_queue():
    """A trigger reached as another task's `upstream` answers a push made in
    its own action, and fires its callback exactly once.

    The queue is registered at registration, not only by `exec_root_tasks`, so
    the documented `ctx.xcom[queue_name].push(...)` form works on a trigger that
    was never a root.
    """
    sink: list = []
    trigger = BaseTrigger(
        name="upstream-trigger",
        queue_name="events",
        action=lambda ctx: ctx.xcom["events"].push("payload"),
        callback=RecordingCallback("once", sink, queue_name="events"),
    )
    downstream = BaseTask(
        name="downstream",
        upstream=[trigger],
        action=lambda ctx: "done",
    )
    shared_ctx = SharedContext(input={})
    session = Session(shared_ctx=shared_ctx, state_logger=MagicMock())

    result = await downstream.async_run(session=session)

    assert result == "done"
    assert "events" in shared_ctx.xcom
    assert sink == [("once", ["payload"])]


@pytest.mark.asyncio
async def test_a_trigger_run_as_the_main_task_listens_on_its_queue_once():
    """The `exec_root_tasks` path still registers, and only once: the trigger's
    own chain reaches the same queue afterwards and must not register again."""
    sink: list = []
    trigger = BaseTrigger(
        name="main-trigger",
        queue_name="events",
        action=lambda ctx: ctx.xcom["events"].push("payload"),
        callback=RecordingCallback("once", sink, queue_name="events"),
    )
    session = Session(shared_ctx=SharedContext(input={}), state_logger=MagicMock())

    await trigger.exec_root_tasks(session)

    assert sink == [("once", ["payload"])]


def test_a_trigger_gets_its_own_color_and_icon_by_default():
    """`BaseTrigger` defaults to cyan and ✨ when neither is supplied."""
    trigger = BaseTrigger(name="watch")
    assert trigger.color == CYAN
    assert trigger.icon == "✨"


def test_an_explicit_color_or_icon_wins_over_the_trigger_default():
    trigger = BaseTrigger(name="watch", color=99, icon="🔔")
    assert trigger.color == 99
    assert trigger.icon == "🔔"


@pytest.mark.asyncio
async def test_a_failing_callback_does_not_orphan_its_siblings():
    """The fan-out lets every callback settle before it surfaces the failure."""
    import asyncio

    finished: list[str] = []

    class BrokenCallback(AnyCallback):
        async def async_run(self, parent_session, session):
            raise RuntimeError("callback exploded")

    class SlowCallback(AnyCallback):
        async def async_run(self, parent_session, session):
            await asyncio.sleep(0.05)
            finished.append("slow")

    trigger = BaseTrigger(
        name="test_trigger",
        action=lambda ctx: "payload",
        callback=[BrokenCallback(), SlowCallback()],
    )
    session = Session(shared_ctx=SharedContext(input={}), state_logger=MagicMock())
    # What had finished at the moment the fan-out itself ended.
    finished_when_fanout_ended: list[list[str]] = []
    defer_coro = session.defer_coro

    def watch_fanout(coro):
        coro.add_done_callback(lambda _: finished_when_fanout_ended.append(finished[:]))
        defer_coro(coro)

    session.defer_coro = watch_fanout

    with pytest.raises(RuntimeError, match="callback exploded"):
        await trigger.exec_root_tasks(session)

    assert finished_when_fanout_ended == [["slow"]]
