"""Which model call a usage line belongs to, and which conversation wrote it."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.feature_config import get_session_ui
from zrb.llm.contracts.shared.usage_log.constants import COMPONENT_MAIN

# Set while a nested run is not the conversation's own: the sub-agent that owns
# the run tags it, and every line written underneath inherits it without the
# call sites knowing who called them.
_current_component: ContextVar[str] = ContextVar(
    "usage_component", default=COMPONENT_MAIN
)


@contextmanager
def usage_component(component: str) -> Iterator[None]:
    """Attribute every line written inside this block to *component*."""
    token = _current_component.set(component)
    try:
        yield
    finally:
        _current_component.reset(token)


def current_component() -> str:
    """The component a line written right now belongs to."""
    return _current_component.get()


def current_conversation_name() -> str:
    """The conversation a line written right now belongs to, or "".

    The session's own UI is the authority, because it is the one the user sees
    and it is bound for the whole conversation (`_bound_session_ui`), so a
    compaction, a judge, a hook and a namer all read the same name. A run's UI
    is the fallback for a headless task that was handed one.

    A name here is not the identity: `UsageRecord.session_key` strips the slug a
    rename appends, so a name read before a rename still files the line in the
    same conversation.
    """
    for ui in (get_session_ui(), get_current_ui()):
        session = getattr(ui, "session", None)
        name = getattr(session, "conversation_session_name", "")
        if name:
            return str(name)
    return ""
