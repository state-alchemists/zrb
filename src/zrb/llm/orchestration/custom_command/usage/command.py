"""`/usage`: what the local log has consumed, accumulated by default.

Reads the local usage log (`zrb.llm.contracts.shared.usage_log`) rather than asking a provider,
the way Claude Code's own `/usage` is computed from local session history. The
numbers are pydantic-ai's, recorded at the end of each run: tokens, prompt-cache
reads, request and tool-call counts, and a cost when the model is priced. A
compaction writes a line of its own (`summarization`), so the summarizer's spend
is reported beside the turns instead of disappearing into them.

One line is not from the log: the resume line reads the session's own history
and says what the next turn would cost to pick it back up (`read_resume`). Every
other number here describes a turn that has already been paid for.

No argument means every recorded run, not just this conversation; `session` is
one word away.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.shared.usage_log import KIND_SUMMARIZATION, UsageRecord
from zrb.llm.orchestration.custom_command.action_command import ActionCommand
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.orchestration.custom_command.usage.compaction_section import (
    render_compaction_section,
)
from zrb.llm.orchestration.custom_command.usage.component_section import (
    render_component_section,
)
from zrb.llm.orchestration.custom_command.usage.context_section import (
    render_context_section,
)
from zrb.llm.orchestration.custom_command.usage.format import (
    format_idle,
    format_tokens,
)
from zrb.llm.orchestration.custom_command.usage.memory import render_memory_section
from zrb.llm.orchestration.custom_command.usage.model_table import (
    render_footer,
    render_model_table,
)
from zrb.llm.orchestration.custom_command.usage.resume import (
    FRESH_SESSION_TOKENS,
    ResumeReading,
    read_resume,
)
from zrb.llm.orchestration.custom_command.usage.tools import (
    get_registered_tool_names,
    render_tools_section,
)
from zrb.llm.orchestration.custom_command.usage.window import (
    DEFAULT_PERIOD,
    PERIODS,
    read_period_records,
)

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI


def create_usage_commands() -> list[AnyCustomCommand]:
    """One command per configured alias.

    No fallback to a default alias: `CFG.LLM_UI_COMMAND_USAGE` already carries
    `/usage`. An empty list would mean "off", as it does for every other UI
    command — though today the env knob cannot express it, because an empty
    value is read as unset (see `EnvField`), so the knob keeps its default.

    The reply is a table, and a table in the transcript scrolls away the moment
    the next turn starts, so it is drawn in a panel where the UI has one.
    """
    return [
        ActionCommand(
            alias,
            _handle_usage,
            args=["period"],
            description=(
                "/usage [session|today|week|all] — tokens, cache and cost "
                "(default: every recorded run)"
            ),
            can_run_while_thinking=True,
            complete_arg=_complete_period,
            panel_title="Usage",
        )
        for alias in CFG.LLM_UI_COMMAND_USAGE
    ]


def render_usage(
    records: list[UsageRecord],
    label: str,
    registered_tools: list[str] | None = None,
    resume: ResumeReading | None = None,
) -> str:
    """The body for one window: its label, the table, the footer, then the
    resume line and the Compaction, Tools and Memory sections when each has
    data for it.

    The panel draws the title, so the body opens with the window it covers
    rather than repeating the word "Usage". A window with no runs still reports
    the store: the table describes runs, and the store needs none to exist.

    *resume* is the one line about the next turn instead of the last, and the
    only one read from the session rather than the log; it sits directly under
    the footer because the reader decides whether to continue, not how a past
    turn broke down.

    Compaction lines stay out of the table and the footer. A compaction is not a
    turn: it is a separate charge, it is often carried by the small model
    `/model small` set, and it reads a prompt cache the turns had already left
    cold — counted in the per-model rows it would change what the cache share and
    the run count mean. It gets its own section, with the table's own columns.
    A record whose kind this version does not know stays in the turn totals:
    tokens the user paid for are worse lost than filed one section too wide.
    """
    turns = [record for record in records if record.kind != KIND_SUMMARIZATION]
    memory = render_memory_section(turns)
    if not records:
        return _render_no_usage(label, memory, resume)
    if registered_tools is None:
        registered_tools = get_registered_tool_names()
    lines = [f"  {label}", ""]
    if turns:
        lines.extend([render_model_table(turns), "", *render_footer(turns)])
    else:
        lines.append("  No turn recorded for this window.")
    # Outside the turns branch: the line is about the session, so a window
    # holding only a compaction still gets it.
    resume_line = _render_resume_line(resume)
    if resume_line:
        lines.append(resume_line)
    for section in (
        render_component_section(records),
        render_context_section(turns),
        render_compaction_section(records),
        render_tools_section(turns, registered_tools),
        memory,
    ):
        if section:
            lines.extend(["", *section])
    return "\n".join(lines)


def _handle_usage(kwargs: dict[str, str], ui: "AnyUI | None") -> str:
    period = (kwargs.get("period") or "").strip().lower() or DEFAULT_PERIOD
    if period not in PERIODS:
        return f"  /usage takes one of: {', '.join(PERIODS)}"
    records, label = read_period_records(period, ui)
    return render_usage(records, label, resume=read_resume(ui))


def _complete_period(arg_prefix: str) -> list[str]:
    """The periods that start with what has been typed, so `/usage <tab>` lists
    them instead of silently offering nothing."""
    prefix = arg_prefix.strip().lower()
    return [period for period in PERIODS if period.startswith(prefix)]


def _render_no_usage(
    label: str, memory: list[str], resume: ResumeReading | None
) -> str:
    """The window said nothing about runs; the store may still have something.

    `writes` and `recall` are window numbers and are already absent from an
    empty record list, so what can appear here is the store as it is now. The
    resume line belongs above them for the same reason it belongs in the main
    body: it describes the session, not the window.
    """
    lines = [f"  No usage recorded for {label}."]
    for extra in (_render_resume_line(resume), *memory):
        if extra:
            lines.extend(["", extra])
    return "\n".join(lines)


def _render_resume_line(resume: ResumeReading | None) -> str:
    """The one line about the next turn, or an empty string when none is due.

    Three facts, because deciding whether to continue needs all three: how long
    the conversation has sat, how much history is in it, and what each choice
    costs next. The resume figure is the history itself — a lapsed cache is
    re-sent whole — so it is not computed a second time.
    """
    if resume is None:
        return ""
    history = format_tokens(resume.history_tokens)
    return (
        f"  {'resume':<8}last turn {format_idle(resume.idle_seconds)} ago · "
        f"{history} tokens of history · ~{history} fresh to resume vs "
        f"~{format_tokens(FRESH_SESSION_TOKENS)} to start over"
    )
