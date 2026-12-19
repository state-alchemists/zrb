"""Snapshot rewind slash-command helpers for `BaseUI`."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.conversation_edits import (
    truncate_conversation,
)
from zrb.util.cli.style import stylize_error, stylize_muted, stylize_warning

if TYPE_CHECKING:
    from zrb.llm.capabilities.snapshot.manager import SnapshotManager
    from zrb.llm.presentation.ui.base.ui import BaseUI

logger = logging.getLogger(__name__)


class BaseUIRewindCommands:
    """Handle `/rewind` snapshot listing and restoration for `BaseUI`."""

    def __init__(self, base_ui: "BaseUI") -> None:
        self._base_ui = base_ui

    def is_rewind_handled(self, text: str) -> bool:
        text = text.strip()
        for cmd in self._base_ui.rewind_commands:
            if not (
                text.lower() == cmd.lower()
                or text.lower().startswith(cmd.lower() + " ")
            ):
                continue
            if not self._base_ui.snapshot_manager:
                self._base_ui.append_to_output(
                    stylize_warning(self._get_unavailable_message())
                )
                return True
            arg = text[len(cmd) :].strip()
            task = asyncio.create_task(self._execute_rewind(cmd, arg))
            self._base_ui.background_tasks.add(task)
            task.add_done_callback(self._base_ui.background_tasks.discard)
            return True
        return False

    async def _execute_rewind(self, cmd: str, arg: str) -> None:
        snapshot_manager = self._base_ui.snapshot_manager
        if snapshot_manager is None:
            return
        if snapshot_manager.unavailable_reason:
            self._base_ui.append_to_output(
                stylize_warning(
                    "\n  ⏳ Rewind is off for this session: "
                    f"{snapshot_manager.unavailable_reason}.\n"
                )
            )
            return
        # list_snapshots shells out to git; keep it off the UI thread.
        snapshots = await asyncio.to_thread(snapshot_manager.list_snapshots)
        if arg:
            sha, message_count = self._resolve_snapshot_arg(snapshots, arg)
            if sha is None and message_count is None:
                return
            await self._restore_snapshot(snapshot_manager, sha, message_count)
        else:
            self._show_snapshot_list(cmd, snapshots)

    def _get_unavailable_message(self) -> str:
        prefix = CFG.ENV_PREFIX
        if not CFG.LLM_REWIND_ENABLED:
            return (
                "\n  ⏳ Rewind is not enabled.\n"
                f"     Set {prefix}_LLM_REWIND_ENABLED=on and restart.\n"
            )
        return (
            "\n  ⏳ Rewind is unavailable in this session — it needs a named "
            f"conversation and a snapshot directory ({prefix}_LLM_SNAPSHOT_DIR).\n"
        )

    def _resolve_snapshot_arg(
        self, snapshots: list, arg: str
    ) -> tuple[str | None, int | None]:
        try:
            idx = int(arg) - 1
            if 0 <= idx < len(snapshots):
                return snapshots[idx].sha, snapshots[idx].message_count
            self._base_ui.append_to_output(
                stylize_error(f"\n  ❌ No snapshot at index {arg}\n")
            )
            return None, None
        except ValueError:
            for snap in snapshots:
                if snap.sha.startswith(arg):
                    return snap.sha, snap.message_count
            return arg, None

    def _show_snapshot_list(self, cmd: str, snapshots: list) -> None:
        if not snapshots:
            self._base_ui.append_to_output(
                stylize_muted(
                    "\n  No snapshots yet. Snapshots are taken "
                    "before each AI turn.\n"
                )
            )
            return
        lines = ["\n  Snapshots (newest first):"]
        for i, snap in enumerate(snapshots, 1):
            lines.append(f"  {i:>3}. [{snap.sha[:8]}] {snap.timestamp}  {snap.label}")
        lines.append(f"\n  Use `{cmd} <number>` or `{cmd} <sha>` to restore.\n")
        self._base_ui.append_to_output(stylize_muted("\n".join(lines)))

    async def _restore_snapshot(
        self,
        snapshot_manager: "SnapshotManager",
        sha: str | None,
        message_count: int | None,
    ) -> None:
        if sha is None:
            return
        self._base_ui.is_thinking = True
        self._base_ui.display.invalidate_ui()
        try:
            self._base_ui.append_to_output(
                stylize_muted(f"\n  ⏪ Restoring snapshot {sha[:8]}...\n")
            )
            outcome = await snapshot_manager.restore_snapshot(sha)
            if outcome.restored:
                if message_count is not None:
                    try:
                        truncate_conversation(
                            self._base_ui.history_manager,
                            self._base_ui.conversation_session_name,
                            message_count,
                        )
                    except Exception as e:
                        logger.warning(f"Failed to rewind conversation history: {e}")
                self._base_ui.append_to_output(
                    _describe_restore(sha, outcome.left_behind)
                )
            else:
                self._base_ui.append_to_output(
                    stylize_error("\n  ❌ Failed to restore snapshot.\n")
                )
        finally:
            self._base_ui.is_thinking = False
            self._base_ui.display.invalidate_ui()


def _describe_restore(sha: str, left_behind: tuple[str, ...]) -> str:
    if not left_behind:
        return stylize_muted(f"\n  ✅ Snapshot {sha[:8]} restored.\n")
    listing = "".join(f"\n     - {path}" for path in left_behind)
    return stylize_warning(
        f"\n  ❗ Snapshot {sha[:8]} restored, except these files, which may "
        f"not have been written:{listing}\n"
        "     Close programs holding them or fix their permissions, then run the "
        "same /rewind again.\n"
    )
