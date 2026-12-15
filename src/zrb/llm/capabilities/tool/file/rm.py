"""`Rm`: removes a file, an empty directory, or a whole tree when `recursive`.

Irreversible, with no trash. Refusing a path this run never listed is
`observation`'s check; this module only asks it and reports the outcome.
"""

import errno
import os
import shutil
from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.file.observation import check_listed
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path


@requires_purpose
def remove_file(
    path: Annotated[str, Field(description="Path to remove.")],
    recursive: Annotated[
        bool, Field(description="True also removes a non-empty directory.")
    ] = False,
    purpose: Purpose = "",
) -> str:
    """
    Removes a file or directory. Use it instead of Shell `rm`. Irreversible —
    there is no trash; the bytes are gone.

    Refused unless this session has Read the file, or LS/Glob'd its parent
    directory (or, for `recursive=True`, LS/Glob'd the directory itself) —
    see the `[SYSTEM SUGGESTION]` on refusal for the exact fix. That check only
    confirms the path was *named* somewhere this session, not that it is the
    *right* one among similarly-named candidates (e.g. a listing showing both
    `config.json` and `config.old.json`) — verify it is the one you mean
    before removing.
    A temp-directory path that a Shell command of yours named (a redirect
    target, a download, a saved output) counts as seen too.
    """
    abs_path = resolve_worktree_path(path)
    if not os.path.exists(abs_path):
        return (
            f"Error: Path not found: {path}. "
            "[SYSTEM SUGGESTION]: Check the path; use LS to see what exists "
            "in the directory."
        )
    blocked = check_listed(abs_path, recursive=recursive)
    if blocked is not None:
        return blocked
    if os.path.isdir(abs_path) and not os.path.islink(abs_path):
        if recursive:
            try:
                shutil.rmtree(abs_path)
                return f"Removed directory recursively: {path}"
            except Exception as e:
                return (
                    f"Error removing directory {path}: {e}. "
                    "[SYSTEM SUGGESTION]: Verify your permissions and that no process "
                    "is using the directory, then retry."
                )
        try:
            os.rmdir(abs_path)
            return f"Removed empty directory: {path}"
        except OSError as e:
            if e.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                return (
                    f"Error removing directory {path}: {e}. "
                    "[SYSTEM SUGGESTION]: Verify your permissions and that no process "
                    "is using the directory, then retry."
                )
            return (
                f"Error: {path} is a non-empty directory. "
                "[SYSTEM SUGGESTION]: Pass recursive=True to remove it and all its "
                "contents (irreversible)."
            )
    try:
        _unlink(abs_path)
        return f"Removed: {path}"
    except Exception as e:
        return (
            f"Error removing {path}: {e}. "
            "[SYSTEM SUGGESTION]: Verify your permissions and that the file is not "
            "in use, then retry."
        )


def _unlink(abs_path: str) -> None:
    """Remove the file *abs_path* names, through its resolved parent directory.

    The guard judged where the path's parent led a moment ago. Unlinking by the
    name again would follow that parent a second time, and a link swapped in
    between would send the removal somewhere the guard never looked. Opening
    the resolved parent and unlinking inside it fixes the directory the way the
    guard saw it. Where the platform cannot unlink relative to a directory
    (Windows), the resolved path is used instead.
    """
    parent = os.path.realpath(os.path.dirname(abs_path))
    name = os.path.basename(abs_path)
    if os.remove not in os.supports_dir_fd:
        os.remove(os.path.join(parent, name))
        return
    fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.remove(name, dir_fd=fd)
    finally:
        os.close(fd)


tag(remove_file, Capability.EDIT)
