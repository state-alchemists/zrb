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
        """Wait for, check, or kill a background process (started with
        `background=True`, or moved there when a command outran its timeout).

        This is how you wait for slow work: call it with `wait=N` instead of
        running `sleep` in Shell. It returns the moment the process exits, or
        after N seconds with the process still running and how long it has run,
        so you can wait again or pass `kill=True`. No `wait` blocks up to two
        minutes; `wait=0` returns at once.

        A call with a `wait` holds the turn: nothing you say reaches the user
        while it blocks, so answer whatever you owe them first — the reply they
        asked for, or one line naming what you are waiting for — and wait after
        that. `wait=0` asks for the status without blocking, for a turn that
        still has talking to do.

        Each call returns only the output printed since the last read, so polls
        do not repeat the log. Pass `full=True` to read everything still kept.
        A message the user sends during the wait stops it and arrives with the
        result; answer that before you wait again. A wait you report as still
        going needs a process still running under its handle: once it is
        killed, nothing tells you the thing it watched has ended.
        """
        registry = get_shell_background_registry()
        if kill:
            return await registry.kill(handle)
        return await registry.collect(handle, wait, full)

    monitor_process.__name__ = "MonitorProcess"
    tag(monitor_process, Capability.EXECUTE)
    return monitor_process
