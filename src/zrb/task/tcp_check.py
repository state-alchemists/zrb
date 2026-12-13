"""A task that passes once a TCP port accepts a connection.

It opens `host`:`port` and closes it again, polling every `interval` seconds
until the listener answers. An endpoint that speaks HTTP is `HttpCheck`'s."""

import asyncio
from typing import Unpack

from zrb.attr.type import IntAttr, StrAttr
from zrb.config.config import CFG
from zrb.context.any_context import AnyContext
from zrb.task.base.base_task import BaseTask
from zrb.task.base.params import (
    CheckTaskParams,
    reject_non_check_params,
    reject_non_positive_interval,
)
from zrb.util.attr import get_int_attr, get_str_attr

# `open_connection` has no timeout of its own, so a blackholed host would wait
# for the OS (minutes). Bound each probe instead of relying on the parent's
# readiness timeout, which an explicit 0 removes.
_MIN_PROBE_TIMEOUT = 1.0


class TcpCheck(BaseTask):
    def __init__(
        self,
        name: str,
        *,
        host: StrAttr = "localhost",
        port: IntAttr = 80,
        interval: float | None = None,
        **kwargs: Unpack[CheckTaskParams],
    ):
        """Define a task that passes once a TCP port accepts connections.

        Typically used as another task's `readiness_check`.

        Args:
            host: Host to connect to. A literal, a `Tpl` rendered against the
                context, or a callable taking it.
            port: Port to connect to.
            interval: Seconds between attempts. Defaults to
                `CFG.TCP_CHECK_INTERVAL`.

        Every other parameter is `BaseTask`'s, except the retry and readiness
        settings, which belong on the task being checked.
        """
        reject_non_check_params("TcpCheck", dict(kwargs))
        super().__init__(
            name=name,
            **kwargs,
            retries=0,
        )
        self._host = host
        self._port = port
        # None resolves CFG at run time.
        self._interval = interval

    def _get_interval(self) -> float:
        if self._interval is not None:
            source, interval = "`interval`", self._interval
        else:
            configured = CFG.TCP_CHECK_INTERVAL
            source = (
                f"`{CFG.ENV_PREFIX}_TCP_CHECK_INTERVAL` "
                f"(milliseconds, currently {configured})"
            )
            interval = configured / 1000
        reject_non_positive_interval("TcpCheck", source, interval)
        return interval

    def _get_host(self, ctx: AnyContext) -> str:
        return get_str_attr(ctx, self._host, "localhost")

    def _get_port(self, ctx: AnyContext) -> int:
        return get_int_attr(ctx, self._port, 80)

    async def _exec_action(self, ctx: AnyContext) -> bool:
        host = self._get_host(ctx)
        port = self._get_port(ctx)
        interval = self._get_interval()
        while True:
            try:
                ctx.log_info(f"Checking TCP connection on {host}:{port}")
                _, writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port),
                    timeout=_MIN_PROBE_TIMEOUT,
                )
                # Connecting is the signal; a close error must not force a retry.
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception as close_error:
                    ctx.log_info(f"Error closing probe connection: {close_error}")
                ctx.log_info(f"Connection to {host}:{port} established successfully")
                return True
            except asyncio.TimeoutError:
                ctx.log_info(
                    f"No response from {host}:{port} within " f"{_MIN_PROBE_TIMEOUT}s"
                )
            except Exception as e:
                ctx.log_info(f"Error: {e}")
            await asyncio.sleep(interval)
