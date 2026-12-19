"""A task that waits for events instead of running an action.

It owns the queue the events arrive on — an `Xcom` named after the trigger — and
the callbacks each published event fires. Subclasses decide when to publish;
`scheduler` does it on a cron match. The retry, readiness and downstream
machinery is `BaseTask`'s."""

import asyncio
import weakref
from typing import Any, Unpack

from zrb.callback.any_callback import AnyCallback
from zrb.context.shared_context import SharedContext
from zrb.dot_dict.dot_dict import DotDict
from zrb.session.any_session import AnySession
from zrb.session.session import Session
from zrb.task.any_task import AnyTask
from zrb.task.base.base_task import BaseTask
from zrb.task.base.params import ActionTaskParams
from zrb.util.cli.style import CYAN
from zrb.util.run import gather_isolated
from zrb.xcom.xcom import Xcom


class BaseTrigger(BaseTask):
    """A `BaseTask` that fires callbacks when data lands on its XCom queue —
    the base for `Scheduler` and other event-driven tasks."""

    def __init__(
        self,
        name: str,
        *,
        queue_name: str | None = None,
        callback: list[AnyCallback] | AnyCallback | None = None,
        **kwargs: Unpack[ActionTaskParams],
    ):
        """Define a trigger. Other parameters are `BaseTask`'s; `color` and
        `icon` default to cyan `✨`.

        Args:
            queue_name: XCom queue whose pushes fire the callbacks. A plain
                `str`, defaulting to the task name.
            callback: Callback(s) run once data is on the queue.
        """
        if kwargs.get("color") is None:
            kwargs["color"] = CYAN
        if kwargs.get("icon") is None:
            kwargs["icon"] = "✨"
        super().__init__(
            name=name,
            **kwargs,
        )
        self._callbacks = callback if callback is not None else []
        self._queue_name = queue_name
        self._default_readiness_check: AnyTask | None = None
        # Sessions whose exchange queue already carries this trigger's push
        # callback: registering a second one fires every callback twice.
        self._registered_sessions: "weakref.WeakSet[AnySession]" = weakref.WeakSet()

    @property
    def queue_name(self) -> str:
        """Name of the xcom queue carrying this trigger's events, defaulting to its name."""
        if self._queue_name is None:
            return f"{self.name}"
        return self._queue_name

    @property
    def readiness_checks(self) -> list[AnyTask]:
        readiness_checks = super().readiness_checks
        if len(readiness_checks) > 0:
            return readiness_checks
        if self._default_readiness_check is None:
            self._default_readiness_check = BaseTask(
                name=f"{self.name}-check", action=lambda _: True
            )
        return [self._default_readiness_check]

    @property
    def callbacks(self) -> list[AnyCallback]:
        """Callbacks invoked once per triggered event, always as a list."""
        if isinstance(self._callbacks, AnyCallback):
            return [self._callbacks]
        return self._callbacks

    async def exec_root_tasks(self, session: AnySession):
        """Run the dependency graph's roots, listening for events first."""
        self._register_exchange_push_callback(session)
        return await super().exec_root_tasks(session)

    async def exec_chain(self, session: AnySession):
        """Run this task and its successors, listening for events first.

        A trigger reached as another task's upstream enters here, not through
        `exec_root_tasks`, and still has to answer pushes on its queue.
        """
        self._register_exchange_push_callback(session)
        return await super().exec_chain(session)

    def push_exchange_xcom(self, session: AnySession, data: Any):
        """Publish an event to this trigger's queue, firing its callbacks."""
        exchange_xcom = self._get_exchange_xcom(session)
        exchange_xcom.push(data)

    def pop_exchange_xcom(self, session: AnySession) -> Any:
        """Remove and return the oldest pending event.

        Raises:
            IndexError: If no event is pending.
        """
        exchange_xcom = self._get_exchange_xcom(session)
        return exchange_xcom.pop()

    def _register_exchange_push_callback(self, session: AnySession) -> None:
        """Create the exchange queue and register this session's push callback."""
        if session in self._registered_sessions:
            return
        self._registered_sessions.add(session)
        exchange_xcom = self._get_exchange_xcom(session)
        exchange_xcom.append_push_callback(
            lambda: self._exchange_push_callback(session)
        )

    def _exchange_push_callback(self, session: AnySession):
        coro = asyncio.create_task(self._fanout_and_trigger_callback(session))
        session.defer_coro(coro)

    async def _fanout_and_trigger_callback(self, session: AnySession):
        data = self.pop_exchange_xcom(session)
        coros = []
        for callback in self.callbacks:
            xcom_dict = DotDict({self.queue_name: Xcom([data])})
            callback_session = Session(
                shared_ctx=SharedContext(
                    input=dict(session.shared_ctx.input),
                    xcom=xcom_dict,
                    print_fn=self._print_fn,
                ),
                parent=session,
                root_group=session.root_group,
            )
            coros.append(
                asyncio.create_task(
                    callback.async_run(parent_session=session, session=callback_session)
                )
            )
        await gather_isolated(*coros)

    def _get_exchange_xcom(self, session: AnySession) -> Xcom:
        shared_ctx = session.shared_ctx
        if self.queue_name not in shared_ctx.xcom:
            shared_ctx.xcom[self.queue_name] = Xcom()
        return shared_ctx.xcom[self.queue_name]
