"""What a cut does to the children still running: wait, stop, adopt, and say so."""

from __future__ import annotations

import asyncio

from zrb.llm.capabilities.tool.delegate.background import (
    get_background_registry,
    register_background_handle,
)
from zrb.llm.contracts.shared.shell_cut import get_run_shell_cut_signal
from zrb.llm.presentation.ui.buffered.ui import BufferedUI
from zrb.util.string.name import get_random_name


def create_cut_waiter() -> asyncio.Task | None:
    """Return a task that completes on cut signal for the current generation, or None."""
    cut = get_run_shell_cut_signal()
    if cut is None:
        return None
    return asyncio.ensure_future(cut.wait_for_cut(cut.generation))


async def stop_cut_waiter(waiter: asyncio.Task | None) -> None:
    """Cancel an unneeded waiter and suppress its cancellation."""
    if waiter is None or waiter.done():
        return
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)


async def stop_child_runs(runs: list[asyncio.Task]) -> None:
    """Cancel delegations whose parent turn is being cancelled."""
    for run in runs:
        run.cancel()
    await asyncio.gather(*runs, return_exceptions=True)


async def has_run_finished(run: asyncio.Task, cut_wait: asyncio.Task | None) -> bool:
    """Whether *run* finished before *cut_wait* asked this turn to move on."""
    if cut_wait is None:
        await asyncio.wait({run})
        return True
    done, _ = await asyncio.wait({run, cut_wait}, return_when=asyncio.FIRST_COMPLETED)
    return run in done


async def wait_for_children(
    runs: list[asyncio.Task], cut_wait: asyncio.Task | None
) -> None:
    """Wait for every run, or return early when *cut_wait* fires."""
    pending = set(runs)
    while pending:
        waiters = pending if cut_wait is None else pending | {cut_wait}
        done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        if cut_wait is not None and cut_wait in done:
            return
        pending -= done


def adopt_running_child(
    run: asyncio.Task, buffered_ui: BufferedUI, agent_name: str
) -> str:
    """Hand a still-running delegation to the background registry and return its handle."""
    handle = get_random_name(separator="-", add_random_digit=True)
    get_background_registry().adopt(
        handle, agent_name, run, buffered_ui, buffered_ui.session_id
    )
    register_background_handle(handle)
    return handle


def format_moved_to_background_note(handle: str, agent_name: str) -> str:
    """Report a delegation moved to the background and how to collect it."""
    call = f"GetDelegationResult(handle='{handle}'"
    return (
        f"Handle: {handle}\n"
        "[SYSTEM SUGGESTION]: The user sent a message that needs this turn while "
        f"the sub-agent '{agent_name}' was running, so the delegation was moved "
        f"to the background as '{handle}' instead of holding the turn. Read the "
        "message first. It was NOT cancelled, and the work it has already done "
        f"is not lost. Call {call}) to read what it has produced so far, {call}, "
        f"wait=30) to block for it, or {call}, kill=True) to stop it. Do not "
        "delegate the same work again: that starts a second copy."
    )


def format_moved_siblings_note(moved: list[tuple[str, str]], total: int) -> str:
    """Report fanned-out sub-agents moved to the background, one handle each."""
    listing = ", ".join(f"'{handle}' ({agent_name})" for handle, agent_name in moved)
    calls = ", ".join(f"GetDelegationResult(handle='{handle}')" for handle, _ in moved)
    return (
        f"Handles: {listing}\n"
        "[SYSTEM SUGGESTION]: The user sent a message that needs this turn while "
        f"{len(moved)} of the {total} sub-agents in this fan-out were still "
        "running, so those were moved to the background instead of holding the "
        "turn. Read the message first. None was cancelled, and the work they "
        f"have already done is not lost. Call {calls} to collect each result as "
        "it finishes (wait=N blocks for one, kill=True stops it). Do not "
        "delegate the same work again: that starts a second copy."
    )
