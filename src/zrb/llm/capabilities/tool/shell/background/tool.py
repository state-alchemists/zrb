"""The ``MonitorProcess`` tool for handles the background registry holds."""

from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.capabilities.tool.shell.background.registry import (
    get_shell_background_registry,
)

#: How long a call with no `wait` blocks for the process to exit, in seconds. A
#: model that only wants to look at the status passes `wait=0`.
_DEFAULT_WAIT_SECONDS = 120


def create_monitor_process_tool():
    @requires_purpose
    async def monitor_process(
        handle: Annotated[
            str,
            Field(
                description="The handle returned when the process was started with background=True."
            ),
        ],
        kill: Annotated[
            bool,
            Field(description="True terminates the process instead of checking on it."),
        ] = False,
        wait: Annotated[
            float,
            Field(
                description=(
                    "Seconds to block for the process to exit before returning "
                    "(capped by LLM_BACKGROUND_WAIT_MAX). Omitted blocks for "
                    f"{_DEFAULT_WAIT_SECONDS}s; `0` looks at the status and "
                    "returns at once."
                )
            ),
        ] = _DEFAULT_WAIT_SECONDS,
        full: Annotated[
            bool,
            Field(
                description=(
                    "True returns everything the handle still retains, not only "
                    "what was printed since the last read. Use it when an earlier "
                    "read is no longer in front of you."
                )
            ),
        ] = False,
        purpose: Purpose = "",
    ) -> str:
        """Check or kill a process started with `background=True`.

        Returns only what the process printed since the last `MonitorProcess`
        read, under a one-line header with the number of characters: each call
        reads the handle forward, so repeated polls do not copy the same log
        into the transcript again, and a read with nothing new says so and names
        how much is still retained. Pass `full=True` to read everything the
        handle retains — the way back to an earlier read that is no longer in
        front of you. With no `wait`, the call blocks up to two minutes for the
        process to exit; `wait=N` blocks up to N (capped by
        LLM_BACKGROUND_WAIT_MAX), and `wait=0` returns at once. A wait returns
        the instant the process exits; on timeout it returns the running status
        with how long the process has been going, so the next `wait` can cover
        what is left — or `kill=True` to terminate.
        """
        registry = get_shell_background_registry()
        if kill:
            return await registry.kill(handle)
        return await registry.collect(handle, wait, full)

    monitor_process.__name__ = "MonitorProcess"
    tag(monitor_process, Capability.EXECUTE)
    return monitor_process
