"""Broadcasting one approval request to several channels and taking the first answer.

A channel that raises cannot win the race: the watchdog denies only once every
channel has finished without a result. `resolve_approval_channel` returns the lone
channel, wraps two or more in the multiplex, and yields `None` when there are none.
"""

import asyncio
import sys
import traceback

from zrb.config.config import CFG
from zrb.llm.capabilities.approval.any_approval_channel import (
    AnyApprovalChannel,
    ApprovalContext,
    ApprovalResult,
)


class MultiplexApprovalChannel(AnyApprovalChannel):
    """Approval channel that broadcasts approval requests to multiple channels.

    All channels receive the approval request simultaneously.
    The first response wins and cancels pending requests on other channels.

    Usage:
        channel = MultiplexApprovalChannel([
            TerminalApprovalChannel(),
            TelegramApprovalChannel(bot, chat_id),
        ])
        llm_chat.approval_channels = [channel]
    """

    def __init__(self, channels: list[AnyApprovalChannel]):
        self._channels = channels

    async def request_approval(self, context: ApprovalContext) -> ApprovalResult:
        if is_shutdown_requested():
            return ApprovalResult(approved=False, message="Shutdown requested")

        CFG.LOGGER.debug(f"Multiplex request_approval START for {context.tool_name}")

        if not self._channels:
            CFG.LOGGER.debug("Multiplex No channels configured, denying")
            return ApprovalResult(
                approved=False, message="No approval channels configured"
            )

        future: asyncio.Future[ApprovalResult] = (
            asyncio.get_running_loop().create_future()
        )
        tasks = [
            asyncio.create_task(self._request_from_channel(channel, context, future))
            for channel in self._channels
        ]
        watchdog = asyncio.create_task(self._deny_when_all_channels_done(tasks, future))
        try:
            result = await future
            CFG.LOGGER.debug(
                f"Multiplex Returning result: approved={result.approved}, "
                f"message={result.message}"
            )
            return result
        finally:
            # Cancel and reap the losers so nothing outlives this request.
            watchdog.cancel()
            for task in tasks:
                task.cancel()
            await asyncio.gather(watchdog, *tasks, return_exceptions=True)

    async def notify(
        self, message: str, context: ApprovalContext | None = None
    ) -> None:
        if is_shutdown_requested():
            return
        for channel in self._channels:
            try:
                await channel.notify(message, context)
            except Exception as e:
                CFG.LOGGER.debug(f"Approval channel notify failed: {e}")

    async def _request_from_channel(
        self,
        channel: AnyApprovalChannel,
        context: ApprovalContext,
        future: "asyncio.Future[ApprovalResult]",
    ) -> None:
        try:
            result = await channel.request_approval(context)
            CFG.LOGGER.debug(
                f"Multiplex Channel {type(channel).__name__} returned: "
                f"approved={result.approved}"
            )
            if not future.done():
                future.set_result(result)
        except asyncio.CancelledError:
            raise
        except BaseException as e:
            CFG.LOGGER.debug(
                f"Multiplex Channel {type(channel).__name__} "
                f"Exception: {type(e).__name__}: {e}"
            )
            traceback.print_exc()
            # A broken channel must not win the race; the watchdog denies
            # only once every channel has finished without a result.

    async def _deny_when_all_channels_done(
        self,
        tasks: "list[asyncio.Task]",
        future: "asyncio.Future[ApprovalResult]",
    ) -> None:
        await asyncio.gather(*tasks, return_exceptions=True)
        if not future.done():
            future.set_result(
                ApprovalResult(approved=False, message="All approval channels failed")
            )


def is_shutdown_requested() -> bool:
    return getattr(sys, "zrb_shutdown_requested", False)


def resolve_approval_channel(
    channels: list[AnyApprovalChannel],
) -> AnyApprovalChannel | None:
    """Pick the single channel, wrap 2+ in `MultiplexApprovalChannel`, or `None`."""
    if len(channels) == 1:
        return channels[0]
    if len(channels) > 1:
        return MultiplexApprovalChannel(channels)
    return None
