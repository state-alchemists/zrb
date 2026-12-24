"""Background-process section of ``<live-context>``."""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.shared.ambient_state import get_current_chat_session_id

if TYPE_CHECKING:
    from zrb.llm.capabilities.tool.shell.background import (
        BackgroundProcessRow,
        FinishedBackgroundProcessRow,
    )


def render_background_process_lines() -> list[str]:
    """The background-process section for this session, or nothing if it owns none.

    A handle is otherwise named exactly once — in the tool result that created
    it — and a later turn has only that message to go on, which compaction can
    replace. Reporting the live set here makes "there is a process running" a
    standing fact rather than a memory, which is what stops a second copy of it
    being started.

    A process that finished without anyone reading its ending is announced once,
    with the tail of what it wrote: the standing row already says `exited`, but
    that is easy to read past, and the ending is the point at which its output
    stops growing. The announcement never retires the handle — `MonitorProcess`
    still reads the rest — and only the first render after the ending carries
    it, so the tail does not become a second standing copy.

    Reads the registry without consuming it: this is a question, not the poll
    that retires a handle.
    """
    snapshot = _read_registry()
    if snapshot is None:
        return []
    rows, finished = snapshot
    lines: list[str] = []
    if rows:
        lines.extend(_render_running_rows(rows))
    if finished:
        lines.extend(_render_finished_rows(finished))
    return lines


def _read_registry() -> (
    "tuple[list[BackgroundProcessRow], list[FinishedBackgroundProcessRow]] | None"
):
    try:
        # lazy: transitively heavy via internal — the shell tool pulls
        # pydantic on every `import zrb`.
        from zrb.llm.capabilities.tool.shell.background import (
            get_shell_background_registry,
        )

        registry = get_shell_background_registry()
        session_id = get_current_chat_session_id()
        return registry.summary(session_id), registry.announce_finished(session_id)
    except (ImportError, RuntimeError) as e:
        # Unimportable here, or the registry mutated mid-read: a missing
        # section is better than a failed turn.
        CFG.LOGGER.debug(f"Failed to read background processes for live context: {e}")
        return None


def _render_running_rows(rows: "list[BackgroundProcessRow]") -> list[str]:
    lines = ["- Background processes (Shell handles this session still owns):"]
    for row in rows:
        code = row["returncode"]
        status = "running" if code is None else f"exited, code {code}"
        # The description is a command line, or whatever the caller wrote: it
        # must not be able to close this block early. `escape` leaves a normal
        # command untouched and renders `</live-context>` as text.
        description = escape(
            (row["description"] or "unnamed").replace("\n", " ")[:80], quote=False
        )
        lines.append(
            f"  - {row['handle']} ({status}, {_format_elapsed(row['seconds'])}): "
            f"{description}"
        )
    lines.append("  MonitorProcess(handle, wait=0) reads one; kill=True stops it.")
    return lines


def _render_finished_rows(finished: "list[FinishedBackgroundProcessRow]") -> list[str]:
    lines = ["- Finished background processes (their output is unread):"]
    for row in finished:
        # The tail is the process's own output, so it gets the same treatment
        # as a description: one line, and unable to end the block.
        tail = escape(row["output_tail"], quote=False) or "(no output)"
        lines.append(
            f"  - {row['handle']} (exited, code {row['returncode']}, "
            f"{_format_elapsed(row['seconds'])}): {tail}"
        )
    lines.append("  MonitorProcess(handle, wait=0) reads the rest.")
    return lines


def _format_elapsed(seconds: float) -> str:
    """`38s`, `4m12s`, `1h02m` — short enough for one line per process."""
    total = int(seconds)
    if total < 60:
        return f"{total}s"
    if total < 3600:
        return f"{total // 60}m{total % 60:02d}s"
    return f"{total // 3600}h{(total % 3600) // 60:02d}m"
