"""Persist and prune delegated sub-agent conversation transcripts."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

from zrb.config.config import CFG
from zrb.llm.contracts.util.subagent_session_naming import (
    parse_delegated_session,
    subagent_only_directories,
)

if TYPE_CHECKING:
    from zrb.llm.engine.agent.types import ModelMessage


def persist_subagent_history(conversation_name: str, history: list[object]) -> None:
    """Save a sub-agent's transcript under its own conversation name (best-effort).

    Each delegation mints a new name, so files are bounded by pruning to
    ``CFG.LLM_SUBAGENT_HISTORY_RETAIN`` after every write; no backup is kept.
    """
    try:
        # lazy: zrb.llm.capabilities.history_manager transitively loads pydantic_ai.
        from zrb.llm.capabilities.history_manager.file_history_manager import (
            default_history_manager,
        )

        manager = default_history_manager()
        manager.update(conversation_name, cast("list[ModelMessage]", history))
        manager.save(conversation_name, write_backup=False)
        _delete_old_subagent_history()
    except Exception as e:  # noqa: BLE001
        CFG.LOGGER.debug(
            f"Failed to persist sub-agent history '{conversation_name}': {e}"
        )


def _delete_old_subagent_history() -> None:
    """Delete delegated transcripts beyond ``CFG.LLM_SUBAGENT_HISTORY_RETAIN``."""
    retain = CFG.LLM_SUBAGENT_HISTORY_RETAIN
    if retain < 0:
        return
    history_dir = os.path.expanduser(CFG.LLM_HISTORY_DIR)
    if not os.path.isdir(history_dir):
        return
    entries = _collect_delegated_history_entries(history_dir)
    if entries is None or len(entries) <= retain:
        return
    entries.sort(key=lambda item: item[0])
    for _mtime, path in entries[: len(entries) - retain]:
        try:
            os.remove(path)
        except OSError:
            pass


def _collect_delegated_history_entries(
    history_dir: str,
) -> list[tuple[float, str]] | None:
    """Return ``(mtime, path)`` for each delegated transcript, or ``None`` on scan error."""
    # Only `subagent/{agent_type}/`, never the root: a user session whose name
    # merely looks delegated must never be deleted.
    entries: list[tuple[float, str]] = []
    try:
        for directory in subagent_only_directories(history_dir):
            with os.scandir(directory) as it:
                for entry in it:
                    if not entry.name.endswith(".json"):
                        continue
                    if parse_delegated_session(entry.name[: -len(".json")]) is None:
                        continue
                    try:
                        entries.append((entry.stat().st_mtime, entry.path))
                    except OSError:
                        continue
    except OSError:
        return None
    return entries
