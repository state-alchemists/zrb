"""Where a chat session's conversation is kept.

The task holds two knobs — a history manager and a conversation name — and the
inner `LLMTask` cannot run without them resolved. Working out what they are for
the run that is starting is this module's whole job.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from zrb.attr.tpl import Tpl
from zrb.llm.capabilities.history_manager.file_history_manager import (
    default_history_manager,
)
from zrb.llm.orchestration.task.chat.conversation_wiring import get_conversation_wiring

if TYPE_CHECKING:
    from zrb.llm.capabilities.history_manager.any_history_manager import (
        AnyHistoryManager,
    )
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.orchestration.task.history_config import HistoryConfig


def resolve_history_manager(task: "LLMChatTask") -> "AnyHistoryManager":
    """The running conversation's manager, else the task's, else the default store."""
    wiring = get_conversation_wiring()
    if wiring is not None:
        return wiring.history_manager
    manager = task.history_manager
    return default_history_manager() if manager is None else manager


def create_session_history_config(
    task: "LLMChatTask", history_manager: "AnyHistoryManager"
) -> "HistoryConfig":
    """The task's history knobs, with *history_manager* and the live session.

    The inner task's conversation is always the active chat session, and
    `/save` can rename that session mid-run, so the name stays a `Tpl` read per
    request rather than a string captured here.
    """
    return replace(
        task.history_config,
        history_manager=history_manager,
        conversation_name=Tpl("{ctx.input.session}"),
    )
