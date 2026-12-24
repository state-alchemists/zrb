"""A callback that runs one task, fed from the event that fired it.

The input and xcom mappings say which value comes from where, and a callback that
fails is reported rather than allowed to fail the trigger. Firing the callbacks
is `BaseTrigger`'s."""

from __future__ import annotations

import asyncio
import traceback
from typing import TYPE_CHECKING, Any

from zrb.attr.type import StrDictAttr
from zrb.callback.any_callback import AnyCallback
from zrb.config.config import CFG
from zrb.session.any_session import AnySession
from zrb.util.attr import get_str_dict_attr
from zrb.util.string.conversion import to_snake_case
from zrb.xcom.xcom import Xcom

if TYPE_CHECKING:
    from zrb.task.any_task import AnyTask


class Callback(AnyCallback):
    """Run a task after a trigger or scheduler event.

    Maps inputs in, and can publish the result, error and session name back to
    the parent session's xcom.
    """

    def __init__(
        self,
        task: AnyTask,
        input_mapping: StrDictAttr,
        xcom_mapping: dict[str, str] | None = None,
        result_queue: str | None = None,
        error_queue: str | None = None,
        session_name_queue: str | None = None,
    ):
        """Define a callback.

        Args:
            task: The task to be executed by the callback.
            input_mapping: Inputs to hand the task, as a dict of input name to
                value, or a callable taking the context and returning that dict.
                Each value resolves on its own: a bare string is a literal, a
                `Tpl` is rendered against the triggered session's context (which
                is how a value is pulled off the trigger's queue, e.g.
                `Tpl("{ctx.xcom['my-queue'].pop()}")`).
            xcom_mapping: Map of parent session's xcom names to current session's xcom names
            result_queue: The name of the XCom queue in the parent session
                to publish the task result.
            error_queue: The name of the Xcom queue in the parent session
                to publish the task error.
            session_name_queue: The name of the XCom queue in the parent
                session to publish the session name.
        """
        self._task = task
        self._input_mapping = input_mapping
        self._xcom_mapping = xcom_mapping
        self._result_queue = result_queue
        self._error_queue = error_queue
        self._session_name_queue = session_name_queue

    @property
    def task(self) -> AnyTask:
        """The task this callback runs."""
        return self._task

    async def async_run(self, parent_session: AnySession, session: AnySession) -> Any:
        self._maybe_publish_session_name_to_parent_session(
            parent_session=parent_session, session=session
        )
        self._set_session_inputs(session)
        self._link_xcom_to_session(parent_session, session)
        try:
            result = await self._task.async_run(session)
            self._maybe_publish_result_to_parent_session(parent_session, result)
            return result
        except (
            asyncio.CancelledError,
            KeyboardInterrupt,
            SystemExit,
            GeneratorExit,
        ):
            # Swallowing a shutdown request would block it.
            raise
        except BaseException as e:
            ctx = session.get_ctx(self._task)
            ctx.print(traceback.format_exc())
            self._maybe_publish_error_to_parent_session(parent_session, e)
            # Not re-raised: that would cancel sibling callbacks in the fan-out.
            CFG.LOGGER.error(f"Callback task '{self._task.name}' failed: {e!r}")

    def _set_session_inputs(self, session: AnySession) -> None:
        inputs = get_str_dict_attr(session.shared_ctx, self._input_mapping)
        for name, value in inputs.items():
            session.shared_ctx.input[name] = value
            session.shared_ctx.input[to_snake_case(name)] = value

    def _link_xcom_to_session(
        self, parent_session: AnySession, session: AnySession
    ) -> None:
        if self._xcom_mapping is None:
            return
        for parent_xcom_name, current_xcom_name in self._xcom_mapping.items():
            parent_xcom = parent_session.shared_ctx.xcom[parent_xcom_name]
            session.shared_ctx.xcom[current_xcom_name] = parent_xcom

    def _maybe_publish_session_name_to_parent_session(
        self, parent_session: AnySession, session: AnySession
    ):
        self._maybe_publish_to_parent_session(
            parent_session=parent_session,
            xcom_name=self._session_name_queue,
            value=session.name,
        )

    def _maybe_publish_error_to_parent_session(
        self, parent_session: AnySession, error: Any
    ):
        self._maybe_publish_to_parent_session(
            parent_session=parent_session, xcom_name=self._error_queue, value=error
        )

    def _maybe_publish_result_to_parent_session(
        self, parent_session: AnySession, result: Any
    ):
        self._maybe_publish_to_parent_session(
            parent_session=parent_session, xcom_name=self._result_queue, value=result
        )

    def _maybe_publish_to_parent_session(
        self, parent_session: AnySession, xcom_name: str | None, value: Any
    ):
        if xcom_name is None:
            return
        parent_xcom = parent_session.shared_ctx.xcom
        if xcom_name not in parent_xcom:
            parent_xcom[xcom_name] = Xcom([])
        parent_xcom[xcom_name].push(value)
