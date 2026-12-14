"""`Mv`: moves or renames a file or directory, creating the destination's parents.

An existing destination is refused unless this run has already listed it —
`observation` owns that check, and the words the refusal uses.
"""

import os
import shutil
from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.file.observation import check_listed, record_seen
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path


@requires_purpose
def move_file(
    src: Annotated[str, Field(description="Path to move.")],
    dst: Annotated[str, Field(description="Destination path.")],
    purpose: Purpose = "",
) -> str:
    """
    Moves or renames a file or directory. Use it instead of Shell `mv`.
    Missing parent directories of dst are created; overwriting an existing dst
    is refused unless this session has Read it, or List/Glob'd its parent
    directory, first.
    """
    abs_src = resolve_worktree_path(src)
    abs_dst = resolve_worktree_path(dst)
    if not os.path.exists(abs_src):
        return (
            f"Error: Source not found: {src}. "
            "[SYSTEM SUGGESTION]: Check the source path; use LS to see what exists."
        )
    if os.path.exists(abs_dst):
        blocked = check_listed(abs_dst, recursive=False)
        if blocked is not None:
            return blocked
    try:
        os.makedirs(os.path.dirname(abs_dst), exist_ok=True)
        shutil.move(abs_src, abs_dst)
        record_seen(abs_dst)
        return f"Moved: {src} -> {dst}"
    except Exception as e:
        return (
            f"Error moving {src} to {dst}: {e}. "
            "[SYSTEM SUGGESTION]: Verify the destination parent is writable and the "
            "source is not in use, then retry."
        )


tag(move_file, Capability.EDIT)
