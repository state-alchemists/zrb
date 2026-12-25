"""`Write`: creates, replaces, or appends UTF-8 text, then reports diagnostics.

Overwriting waits for the run to have observed the file's current bytes (a temp
file this run's own foreground Shell command created needs none), and a
binary is refused in every mode. The observation check and the per-path lock
come from `observation`, the LSP and static check that follows a write from
`post_write_check`. Changing part of a file belongs to `Edit`.
"""

import os
from typing import Annotated

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.file.observation import (
    check_observed,
    check_writable_text,
    path_write_lock,
    record_observed,
)
from zrb.llm.capabilities.tool.file.post_write_check import (
    compose_write_result,
    format_post_write_diagnostics,
)
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path


@requires_purpose
async def write_file(
    path: Annotated[str, Field(description="File to write.")],
    content: Annotated[str, Field(description="Full UTF-8 text.")],
    mode: Annotated[
        str,
        Field(
            description=(
                '"w" overwrites — refused on an existing file this session '
                "hasn't Read/Written/Edited yet, except a temp file your own "
                'foreground Shell created. "a" appends (large content in '
                "chunks)."
            )
        ),
    ] = "w",
    purpose: Purpose = "",
) -> str:
    """
    Creates a file (and missing parent dirs), replaces one, or appends to one. Use Edit to change part
    of an existing file — rewriting a file you have not just read drops
    everything you did not reproduce, and nothing reports that loss.

    An existing file whose bytes aren't valid UTF-8 (a binary) is refused in
    every mode — this tool writes UTF-8 text only and would corrupt it.

    LSP/static checks run after the write. When they find errors, the result
    opens with `FAILED` and a `[DIAGNOSTIC]` list: the bytes did reach disk,
    so do not re-send them. Read the file and make a targeted fix — the
    requested change is not complete until those errors are gone. Import and
    type findings from the language server are only a `[NOTE]`: verify if relevant.
    """
    if mode not in ("w", "a"):
        # The overwrite gate below keys on "w": any other open() mode would skip it.
        return (
            f'Error: mode must be "w" or "a", got {mode!r}. '
            '[SYSTEM SUGGESTION]: Use "w" to create or replace a file and "a" '
            "to append to one."
        )
    abs_path = resolve_worktree_path(path)
    async with path_write_lock(abs_path):
        return await _write_file_locked(path, abs_path, content, mode)


async def _write_file_locked(path: str, abs_path: str, content: str, mode: str) -> str:
    existed_before = os.path.exists(abs_path)
    if mode == "w" and existed_before:
        # Includes the binary refusal: it precedes the observed-state check.
        blocked = check_observed(abs_path)
        if blocked is not None:
            return blocked
    elif existed_before:
        # Append still refuses binaries, but needs no prior observation.
        blocked = check_writable_text(abs_path)
        if blocked is not None:
            return blocked

    previous_content = _read_previous_content(abs_path) if existed_before else None
    parent = os.path.dirname(abs_path)
    # Reported (not refused) so a path resolved against the wrong base is noticed.
    created_dir = bool(parent) and not os.path.isdir(parent)
    try:
        os.makedirs(parent, exist_ok=True)
        with open(abs_path, mode, encoding="utf-8") as f:
            f.write(content)
    except Exception as e:
        return (
            f"Error writing to file {path}: {e}. "
            "[SYSTEM SUGGESTION]: Check that the parent path is a directory (not a "
            "file), that you have write permission, and that there is free disk "
            "space, then retry."
        )

    # Best-effort; the hash must cover the file's full new state.
    try:
        if mode == "w":
            record_observed(abs_path, content)
        else:
            with open(abs_path, "r", encoding="utf-8") as f:
                record_observed(abs_path, f.read())
    except Exception as e:
        CFG.LOGGER.debug(f"Failed to record observed content for {abs_path}: {e}")

    dir_note = f" (created new directory {parent})" if created_dir else ""
    return compose_write_result(
        f"Successfully wrote to {path}{dir_note}",
        await format_post_write_diagnostics(abs_path, previous_content),
    )


def _read_previous_content(abs_path: str) -> str | None:
    """The file before the write, for the post-write check; None if unreadable."""
    try:
        with open(abs_path, "r", encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


tag(write_file, Capability.EDIT)
