"""What one conversation lends the shared `LLMChatTask` for a run.

The web chat drives one `LLMChatTask` for every conversation. What differs
between conversations is the history store, the UI the replies stream to, the
channel that asks for approval and the hooks' manager, which outlives a single
message so a hook can hold work for later. A conversation binds those here for
the length of its run, and the task's run reads them from here before its own
fields, so nothing on the shared task is changed and put back per message.

The terminal chat binds nothing: it is the task's only conversation, so the
task's own fields are its wiring.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from zrb.llm.capabilities.hook.manager import HookManager

if TYPE_CHECKING:
    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.history_manager.any_history_manager import (
        AnyHistoryManager,
    )
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.presentation.ui.any_ui import AnyUI


@dataclass(frozen=True)
class ConversationWiring:
    """The history, UI, approval and hooks one conversation's run goes through."""

    history_manager: "AnyHistoryManager"
    ui_factories: "tuple[Callable[..., AnyUI], ...]"
    approval_channels: "tuple[AnyApprovalChannel, ...]"
    # Built by the conversation with the task's hook factories already applied
    # (`create_conversation_hook_manager`), so a run uses it as it is.
    hook_manager: HookManager
    # False when the manager is lent to every conversation of the task (one the
    # task was built with): a run then leaves its background hooks alone, since
    # they may be another conversation's, and the session manager settles them
    # once every conversation has ended.
    owns_hook_manager: bool = True


# Bound by the web chat runner around one message's run; `None` everywhere else.
_current_conversation_wiring: ContextVar[ConversationWiring | None] = ContextVar(
    "zrb_conversation_wiring", default=None
)


@contextmanager
def conversation_wiring_scope(wiring: ConversationWiring) -> Iterator[None]:
    """Run the shared chat task through *wiring* inside this block."""
    token = _current_conversation_wiring.set(wiring)
    try:
        yield
    finally:
        _current_conversation_wiring.reset(token)


def get_conversation_wiring() -> ConversationWiring | None:
    """The wiring of the conversation running now, or `None` outside one."""
    return _current_conversation_wiring.get()


def create_conversation_hook_manager(llm_chat_task: "LLMChatTask") -> HookManager:
    """A hook manager for one conversation, with the task's hook factories run once.

    A run that builds its own manager runs the factories on it each time; a
    conversation's manager is reused message after message, so they run here,
    once, when the conversation gets it.
    """
    hook_manager = HookManager()
    for factory in llm_chat_task.hook_factories:
        factory(hook_manager)
    return hook_manager


def resolve_run_hook_manager(llm_chat_task: "LLMChatTask") -> HookManager:
    """The hook manager this run fires its events on.

    A conversation's run uses the conversation's manager as it is. Otherwise the
    run uses the task's configured manager, or a fresh one, runs the task's hook
    factories on it, and records it as the task's active manager, which is the
    one the terminal chat's teardown fires `SessionEnd` on and drains.
    """
    wiring = get_conversation_wiring()
    if wiring is not None:
        return wiring.hook_manager
    hook_manager = (
        HookManager()
        if llm_chat_task.hook_manager is None
        else llm_chat_task.hook_manager
    )
    for factory in llm_chat_task.hook_factories:
        factory(hook_manager)
    llm_chat_task.active_hook_manager = hook_manager
    return hook_manager


def resolve_ui_factories(llm_chat_task: "LLMChatTask") -> "list[Callable[..., AnyUI]]":
    """The UI factories this run builds its UIs from."""
    wiring = get_conversation_wiring()
    if wiring is None:
        return list(llm_chat_task.ui_factories)
    return list(wiring.ui_factories)


def resolve_approval_channels(
    llm_chat_task: "LLMChatTask",
) -> "list[AnyApprovalChannel]":
    """The approval channels this run asks through."""
    wiring = get_conversation_wiring()
    if wiring is None:
        return list(llm_chat_task.approval_channels)
    return list(wiring.approval_channels)
