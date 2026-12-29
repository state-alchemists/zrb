"""Ambient state for tool calls — active worktree, current tool session."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from zrb.llm.contracts.shared.input_source import InputProvenance
from zrb.util.contextvar_scope import scoped
from zrb.util.string.name import get_conversation_key

# Declared here, not in `ask.py`/`worktree.py`, so `live_context.py` can read
# them on the `import zrb` path without loading pydantic.
active_worktree: ContextVar[str] = ContextVar("zrb_active_worktree", default="")

# Effective working directory bound for the current session, hook, or replayed
# batch (e.g. a server running multiple repositories concurrently, or a memory
# reviewer replaying a queue recorded in another project). Takes precedence over
# `active_worktree` and `os.getcwd()`.
current_working_dir: ContextVar[str] = ContextVar("zrb_current_working_dir", default="")

interactive_mode: ContextVar[bool] = ContextVar("zrb_interactive_mode", default=True)

input_provenance: ContextVar[InputProvenance | None] = ContextVar(
    "zrb_input_provenance", default=None
)


# The voice for the utterance being synthesized. The speaker sets it around
# each utterance, so a backend that wraps another still sees it.
current_speech_voice: ContextVar[str] = ContextVar(
    "zrb_current_speech_voice", default=""
)


def get_current_speech_voice() -> str:
    """The voice for the utterance being synthesized; empty means the
    configured voice."""
    return current_speech_voice.get()


# The emotion of the reply being streamed. The emotion feature sets it when it
# strips the leading emoji; speech and hooks read it.
current_reply_emotion: ContextVar[str] = ContextVar(
    "zrb_current_reply_emotion", default=""
)


def get_current_reply_emotion() -> str:
    """The emotion of the reply being streamed; empty when it has none."""
    return current_reply_emotion.get()


def get_interactive_mode() -> bool:
    """Return whether the current chat session is interactive."""
    return interactive_mode.get()


def set_interactive_mode(value: bool) -> None:
    """Set the interactive flag for the current chat session."""
    interactive_mode.set(value)


def get_input_provenance() -> InputProvenance | None:
    """Return the source of the current user turn, when one is known."""
    return input_provenance.get()


def set_input_provenance(value: InputProvenance | None) -> None:
    """Set the source of the current user turn."""
    input_provenance.set(value)


_current_session: ContextVar[str] = ContextVar("zrb_current_session", default="default")

# `ChatSessionManager`'s unique session key (the display name is not unique),
# bound per message in `chat_session_runner.py`.
current_chat_session_id: ContextVar[str] = ContextVar(
    "zrb_current_chat_session_id", default=""
)


def get_current_chat_session_id() -> str:
    """The owning `ChatSessionManager` session_id, or "" outside a chat run."""
    return current_chat_session_id.get()


def get_session_ownership_key(display_name: str = "") -> str:
    """The chat session ID, falling back to the conversation key of
    *display_name* outside web chat, so a renamed conversation keeps its key."""
    return (
        get_current_chat_session_id() or get_conversation_key(display_name) or "default"
    )


def get_current_context_session() -> str:
    """Get the current session name, set by set_current_session() before agent runs."""
    return _current_session.get()


def set_current_session(session_name: str) -> None:
    """Set the current session name so todo tools use the right session automatically."""
    if session_name:
        _current_session.set(session_name)


def get_active_worktree() -> str:
    """Return the active worktree path, or empty string if no worktree is active."""
    return active_worktree.get()


def set_active_worktree(path: str) -> None:
    """Set or clear (pass "") the active worktree path."""
    active_worktree.set(path)


def get_current_working_dir() -> str:
    """Return the bound session/hook working directory, or empty string."""
    return current_working_dir.get()


def set_current_working_dir(path: str) -> None:
    """Set or clear (pass "") the ambient session working directory."""
    current_working_dir.set(path)


@contextmanager
def in_working_dir(cwd: str | None) -> Iterator[None]:
    """Bind *cwd* as the ambient working directory for this block."""
    if not cwd or not cwd.strip():
        yield
        return
    with scoped(current_working_dir, cwd):
        yield


def get_effective_cwd(cwd: str | None = None) -> str:
    """Return the effective working directory for the active session or call.

    Precedence: explicit *cwd* -> bound ``current_working_dir`` -> active
    worktree -> ``os.getcwd()``.
    """
    if cwd and cwd.strip():
        return cwd
    bound = current_working_dir.get()
    if bound:
        return bound
    worktree = get_active_worktree()
    if worktree and os.path.isdir(worktree):
        return worktree
    return os.getcwd()


def resolve_worktree_path(path: str) -> str:
    """Make *path* absolute, against the active worktree when it is relative.

    A worktree entered with `EnterWorktree` is where the turn's work happens, so
    a relative path resolved against the process's own directory would write
    into the checkout the worktree was opened to leave alone. An absolute path
    is the caller's own and is left as given, so naming a file outside the
    worktree still works.
    """
    expanded = os.path.expanduser(path)
    worktree = get_active_worktree()
    if worktree and not os.path.isabs(expanded):
        expanded = os.path.join(worktree, expanded)
    return os.path.abspath(expanded)


def get_current_tool_session() -> str:
    """Return the session name that tool calls should default to."""
    return get_current_context_session()


def set_current_tool_session(session_name: str) -> None:
    """Set the session name that tool calls should default to."""
    set_current_session(session_name)
