"""Shared async off-loop execution and UI notification helpers for web tools."""

import asyncio
import concurrent.futures
import threading

from zrb.llm.contracts.shared.agent_state import get_current_ui

# Slack added to every off-loop call's own timeout. Some primitives (C-level
# getaddrinfo) cannot be interrupted; `run_blocking` still gives up on schedule.
TIMEOUT_MARGIN_SECONDS = 10
LOCAL_PROCESSING_TIMEOUT_SECONDS = 30


def run_blocking(func, *args, timeout: float):
    """Run `func(*args)` in a fresh daemon thread, awaited with a hard timeout.

    Not `asyncio.to_thread`: its executor threads are non-daemon, so a call
    that never returns makes process exit hang joining it.
    """
    future: "concurrent.futures.Future" = concurrent.futures.Future()

    def _complete_future():
        if not future.set_running_or_notify_cancel():
            return
        try:
            future.set_result(func(*args))
        except BaseException as e:  # noqa: BLE001
            future.set_exception(e)

    threading.Thread(target=_complete_future, daemon=True).start()
    return asyncio.wait_for(asyncio.wrap_future(future), timeout=timeout)


def notify(message: str) -> None:
    """Best-effort interim status line for a slow fetch/search; never raises.

    Uses ``stream_to_parent`` so sub-agent activity panels see it too. The
    leading ``\\n`` and two-space indent match ``StreamEventHandler`` output.
    """
    ui = get_current_ui()
    if ui is None:
        return
    try:
        # end="": the message already carries its own leading newline.
        ui.display.stream_to_parent(f"\n  {message}", end="", kind="text")
    except Exception:  # noqa: BLE001
        pass
