"""The hook manager a UI fires a turn's hooks through."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from zrb.llm.capabilities.hook.manager import HookManager, hook_manager


def get_turn_hook_manager(llm_task: Any) -> HookManager:
    """The manager the turns of *llm_task* run with: a chat task's active
    one, else the task's own (the inner LLMTask a chat UI holds is built with
    it), else the process-wide one."""
    return (
        getattr(llm_task, "active_hook_manager", None)
        or getattr(llm_task, "hook_manager", None)
        or hook_manager
    )


def create_cancel_stop_payload(
    reason: str, session: str, first_announcement: bool
) -> dict[str, object]:
    """The Stop payload a cut turn fires, the same from every UI that cuts one.

    No completed transcript exists, so the reviewer stays out and a log-only hook
    writes the event line; `turn_cancelled` rides only on the first announcement,
    so one cut turn leaves one line however many keys were pressed.
    `turn_ended_at` is taken here, at the cut: the memory hooks run in the
    background and may land after the next prompt's recall, which the surface
    ledger tells apart by this time.
    """
    return {
        "reason": reason,
        "session": session,
        "turn_ended_at": datetime.now().astimezone().isoformat(),
        **({"turn_cancelled": True} if first_announcement else {}),
    }
