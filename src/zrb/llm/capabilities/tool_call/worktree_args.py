"""The arguments an approval prompt shows, with a relative path made whole.

The sandbox gate judges the path a call will open, and the tool opens it. A
prompt that named only the spelling therefore asked a reader to approve a file
they could not see, once a worktree was active: `notes.md` approved, and
`<worktree>/notes.md` written.
"""

from __future__ import annotations

from zrb.llm.capabilities.permission.policy import PATH_ARG_KEYS
from zrb.llm.contracts.shared.ambient_state import (
    get_active_worktree,
    resolve_worktree_path,
)


def with_worktree_paths(args: object) -> object:
    """*args* with each path argument shown where the call will reach it.

    Nothing is rewritten without an active worktree, so the prompt reads exactly
    as the model wrote it in the ordinary case. A value that is not a mapping is
    returned untouched: a call whose arguments could not be parsed is not made
    to look parsed.
    """
    if not isinstance(args, dict) or not get_active_worktree():
        return args
    shown = dict(args)
    for key in PATH_ARG_KEYS:
        value = shown.get(key)
        if isinstance(value, str) and value:
            shown[key] = resolve_worktree_path(value)
    return shown
