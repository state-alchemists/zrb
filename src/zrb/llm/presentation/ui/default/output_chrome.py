"""Chrome bars and panels for the default `UI`.

Renders the info bar, sub-agent activity panel, queued-messages panel, status
bar, and badge bar around the transcript pane. Kept separate from `output.py`
so transcript buffer mechanics stay decoupled from layout chrome.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.approval.judge_state import (
    is_shell_judge_auto_approve_enabled_for,
    is_shell_judge_enabled_for,
)
from zrb.llm.capabilities.sandbox.state import is_sandbox_enabled_for
from zrb.llm.contracts.shared.agent_activity import agent_activity_registry
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.llm.presentation.ui.base.paint_timing import paint_timing
from zrb.util.cli.terminal import get_terminal_size
from zrb.util.truncate import truncate_display

if TYPE_CHECKING:
    from prompt_toolkit.formatted_text import (
        AnyFormattedText,
        StyleAndTextTuples,
    )

    from zrb.llm.presentation.ui.default.ui import UI

# Keys match `BaseUIModelCommands.current_cycle_mode()`.
_MODE_STATUS_LABELS = {
    "normal": "normal",
    "accept_edits": "accept-edits",
    "plan": "plan",
    "yolo": "yolo",
    "custom": "custom-yolo",
}

_MAX_QUEUED_LINES = 5
_QUEUED_LINE_CHARS = 60


def format_elapsed(seconds: float) -> str:
    """Format an elapsed-time count as a compact human string.

    ``45s`` under a minute, ``12m 34s`` under an hour, ``2h 5m 3s`` beyond.
    ``0s`` for zero or negative values.
    """
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m {secs}s"


class UIOutputChrome:
    """Renders the info bar, status bar, badge bar, and side panels."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui
        self._confirmation_dots = 0
        self._thinking_dots = 0

    def get_info_bar_text(self) -> "AnyFormattedText":
        """Build the info bar as `(style, text)` fragments.

        Uses raw fragments rather than HTML so style knobs hold full
        prompt_toolkit style strings and runtime values cannot break markup.
        """
        model_name = self._get_model_name()
        line1: StyleAndTextTuples = [
            ("", " 🤖 "),
            ("bold", "Model:"),
            ("", f" {model_name} "),
        ]
        line2: StyleAndTextTuples = [
            ("", " 📋 "),
            ("bold", "Plan Mode:"),
            ("", " "),
            self._get_plan_switch_fragment(),
            ("", " | 🤠 "),
            ("bold", "YOLO:"),
            ("", " "),
            self._get_yolo_switch_fragment(),
            ("", " | 🐚 "),
            ("bold", "Sandbox:"),
            ("", " "),
            self._get_sandbox_switch_fragment(),
            ("", " | 🔨 "),
            ("bold", "Judge:"),
            ("", " "),
            self._get_judge_switch_fragment(),
        ]
        line3: StyleAndTextTuples = [
            ("", "💬 "),
            ("bold", "Session:"),
            ("", f" {self._ui.conversation_session_name} "),
            ("", " "),
            *self._get_sub_agent_fragments(),
        ]
        line4: StyleAndTextTuples = [
            ("", " 📂 "),
            ("bold", "Dir:"),
            ("", f" {self._ui.cwd} | 🌿 "),
            ("bold", "Git:"),
            ("", f" {self._ui.git_info} "),
        ]

        total_cols = get_terminal_size().columns
        return [
            *_center_formatted_line(line1, total_cols),
            ("", "\n"),
            *_center_formatted_line(line2, total_cols),
            ("", "\n"),
            *_center_formatted_line(line3, total_cols),
            ("", "\n"),
            *_center_formatted_line(line4, total_cols),
        ]

    def get_agent_activity_text(self) -> "AnyFormattedText":
        """One line per running sub-agent: `#ordinal name · task — activity`.

        Empty when nothing is delegating so the panel collapses to zero height.
        While viewing a sub-agent, shows only the hint to return to the parent.
        """
        if getattr(self._ui, "viewing_agent_id", None) is not None:
            return [(CFG.LLM_UI_STYLE_FAINT, "Press ← to return to the parent")]
        session_key = get_session_ownership_key(self._ui.conversation_session_name)
        agents = agent_activity_registry.active(session_id=session_key)
        # lazy: transitively heavy via internal — live_session.py imports
        # run_agent (zrb.llm.engine.agent.run.runner), which pulls in pydantic_ai.
        from zrb.llm.orchestration.subagent.live_session import (
            live_subagent_session_registry,
        )

        live = live_subagent_session_registry.active(session_id=session_key)
        if not agents and not live:
            return []
        rows: StyleAndTextTuples = []
        for agent in agents:
            label = f" 🔧 #{agent.ordinal} {agent.name}"
            if agent.task:
                label += f" · {_truncate_first_line(agent.task, 50)}"
            if agent.last_line:
                label += f" — {_truncate_first_line(agent.last_line, 40)}"
            rows.append((CFG.LLM_UI_STYLE_THINKING, label))
        if agents:
            rows.append((CFG.LLM_UI_STYLE_FAINT, " ↓ talk to a sub-agent"))
        return _join_fragment_lines(rows)

    def get_queued_messages_text(self) -> "AnyFormattedText":
        """List messages waiting for the running turn, oldest first.

        Empty when nothing is queued so the panel collapses to zero height.
        """
        queue = getattr(self._ui, "effective_message_queue", None)
        entries = queue.pending() if queue is not None else ()
        if not entries:
            return []
        recalled = getattr(self._ui, "queued_edit_entry", None)
        rows: StyleAndTextTuples = [
            ("", f" 📥 {len(entries)} queued · ↑ edit · Ctrl+X drop · Ctrl+G send now")
        ]
        for index, entry in enumerate(entries[:_MAX_QUEUED_LINES], start=1):
            is_recalled = entry is recalled
            rows.append(
                (
                    CFG.LLM_UI_STYLE_STATUS if is_recalled else CFG.LLM_UI_STYLE_FAINT,
                    f"{'▸' if is_recalled else ' '}{index}. "
                    f"{_truncate_first_line(entry.text, _QUEUED_LINE_CHARS)}",
                )
            )
        hidden = len(entries) - _MAX_QUEUED_LINES
        if hidden > 0:
            rows.append((CFG.LLM_UI_STYLE_FAINT, f"   … and {hidden} more"))
        return _join_fragment_lines(rows)

    def get_status_bar_text(self) -> "AnyFormattedText":
        """Build the status bar for confirmation, thinking, or ready states."""
        paint_timing.note_screen_painted()
        if self._ui.confirmation.current is not None:
            return self._get_confirmation_status_fragments()
        if self._ui.is_thinking:
            return self._get_thinking_status_fragments()
        return self._get_ready_status_fragments()

    def get_badge_bar_text(self) -> "AnyFormattedText":
        """Render feature status badges on a dedicated row above the status bar."""
        badges = self._ui.status_badges
        if not badges:
            return []
        return [(CFG.LLM_UI_STYLE_STATUS, f" {'  ·  '.join(badges)} ")]

    def _get_model_name(self) -> str:
        model = self._ui.model
        if not model:
            return "Unknown"
        if isinstance(model, str):
            return model
        if hasattr(model, "model_name"):
            return str(getattr(model, "model_name"))
        return str(model)

    def _get_plan_switch_fragment(self) -> tuple[str, str]:
        return self._get_switch_fragment(
            bool(getattr(self._ui, "plan_mode_active", False))
        )

    def _get_yolo_switch_fragment(self) -> tuple[str, str]:
        yolo = self._ui.yolo
        if yolo is True:
            return (_format_bold_style(CFG.LLM_UI_STYLE_INFO_YOLO_ON), "ON ")
        if isinstance(yolo, frozenset) and yolo:
            tools_str = ",".join(sorted(yolo))
            return (
                _format_bold_style(CFG.LLM_UI_STYLE_INFO_YOLO_PARTIAL),
                f"[{tools_str}]",
            )
        return (CFG.LLM_UI_STYLE_INFO_YOLO_OFF, "OFF")

    def _get_sandbox_switch_fragment(self) -> tuple[str, str]:
        """Info-bar sandbox switch (`On `/`Off`) matching the live policy."""
        return self._get_switch_fragment(is_sandbox_enabled_for(self._ui))

    def _get_judge_switch_fragment(self) -> tuple[str, str]:
        """Info-bar judge switch: `AUTO`, `On `, or `Off`."""
        if is_shell_judge_auto_approve_enabled_for(self._ui):
            return (_format_bold_style(CFG.LLM_UI_STYLE_INFO_YOLO_ON), "AUTO")
        return self._get_switch_fragment(is_shell_judge_enabled_for(self._ui))

    def _get_switch_fragment(self, is_enabled: bool) -> tuple[str, str]:
        if is_enabled:
            return (_format_bold_style(CFG.LLM_UI_STYLE_INFO_PLAN_ON), "On ")
        return (CFG.LLM_UI_STYLE_INFO_PLAN_OFF, "Off")

    def _get_sub_agent_fragments(self) -> list[tuple[str, str]]:
        """Fragments announcing an active persona or viewed sub-agent."""
        persona = getattr(self._ui, "persona", None)
        active_persona = None if persona is None else persona.active_subagent
        viewing_agent_id = getattr(self._ui, "viewing_agent_id", None)
        viewing_name = None
        if viewing_agent_id:
            # lazy: transitively heavy via internal — live_session.py imports
            # run_agent (zrb.llm.engine.agent.run.runner), which pulls in pydantic_ai.
            from zrb.llm.orchestration.subagent.live_session import (
                live_subagent_session_registry,
            )

            session = live_subagent_session_registry.get(
                get_session_ownership_key(self._ui.conversation_session_name),
                viewing_agent_id,
            )
            if session is not None:
                viewing_name = session.agent_name
        if not (active_persona or viewing_name):
            return []
        name = viewing_name if viewing_name is not None else active_persona
        suffix = " (viewing · ← back)" if viewing_name else ""
        return [
            ("", "| 🎭 "),
            ("bold", "Sub-agent:"),
            ("", f" {name}{suffix} "),
        ]

    def _get_confirmation_status_fragments(self) -> "StyleAndTextTuples":
        self._confirmation_dots, dot_str = _advance_dots(self._confirmation_dots)
        return [
            (
                CFG.LLM_UI_STYLE_CONFIRMATION,
                f" 👋 {self._ui.assistant_name} is waiting for confirmation{dot_str} ",
            ),
            *self._get_status_sandbox_fragments(),
        ]

    def _get_thinking_status_fragments(self) -> "StyleAndTextTuples":
        self._thinking_dots, dot_str = _advance_dots(self._thinking_dots)
        queued = cast(int, getattr(self._ui, "queued_message_count", 0))
        working_duration = self._get_working_duration()
        duration_suffix = f" ({working_duration})" if working_duration else ""
        return [
            (
                CFG.LLM_UI_STYLE_THINKING,
                f" ⏳ {self._ui.assistant_name} is working"
                f"{duration_suffix}{dot_str} ",
            ),
            *self._get_tool_duration_fragments(),
            *([(CFG.LLM_UI_STYLE_STATUS, f" 📥 {queued} queued ")] if queued else []),
            *self._get_token_usage_fragments(),
            *self._get_status_sandbox_fragments(),
        ]

    def _get_ready_status_fragments(self) -> "StyleAndTextTuples":
        get_mode = getattr(self._ui, "current_cycle_mode", None)
        mode = cast(str, get_mode()) if callable(get_mode) else "normal"
        return [
            (CFG.LLM_UI_STYLE_STATUS, " 🚀 Ready "),
            (
                _get_mode_status_style(mode),
                f" {_MODE_STATUS_LABELS.get(mode, mode)} ",
            ),
            (f"fg:{CFG.LLM_UI_STYLE_FAINT}", "shift+tab to cycle "),
            *self._get_token_usage_fragments(),
            *self._get_status_sandbox_fragments(),
        ]

    def _get_status_sandbox_fragments(self) -> "StyleAndTextTuples":
        """Status-bar sandbox indicator read from the active containment policy."""
        if not is_sandbox_enabled_for(self._ui):
            return []
        return [(f"fg:{CFG.LLM_UI_STYLE_FAINT}", " 🐚 sandboxed ")]

    def _get_working_duration(self) -> str:
        if not CFG.LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED:
            return ""
        started_at = getattr(self._ui, "working_started_at", None)
        if started_at is None:
            return ""
        return format_elapsed(time.monotonic() - started_at)

    def _get_tool_duration_fragments(self) -> "StyleAndTextTuples":
        if not CFG.LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED:
            return []
        running = getattr(self._ui, "running_tool", None)
        if running is None:
            return []
        elapsed = time.monotonic() - running.started_at
        return [
            (
                f"fg:{CFG.LLM_UI_STYLE_FAINT}",
                f" 🧰 {running.tool_name} {format_elapsed(elapsed)} ",
            )
        ]

    def _get_token_usage_fragments(self) -> "StyleAndTextTuples":
        usage_part = getattr(self._ui, "usage", None)
        input_tokens, output_tokens = cast(
            tuple[int, int], getattr(usage_part, "session_token_usage", (0, 0))
        )
        if not input_tokens and not output_tokens:
            return []
        text = (
            f" 💸 {_format_token_count(input_tokens)} in · "
            f"{_format_token_count(output_tokens)} out"
        )
        cached = cast(int, getattr(usage_part, "session_cache_read_tokens", 0))
        if cached:
            text += f" · {_format_token_count(cached)} cached"
        context = cast(int, getattr(usage_part, "context_tokens", 0))
        if context:
            text += f" · 🧠 {_format_token_count(context)} ctx"
        return [
            (CFG.LLM_UI_STYLE_FAINT, "\n"),
            (f"fg:{CFG.LLM_UI_STYLE_FAINT}", text + " "),
        ]


def _advance_dots(current: int) -> tuple[int, str]:
    next_dots = (current + 1) % 4
    return next_dots, "." * next_dots + " " * (3 - next_dots)


def _truncate_first_line(text: str, limit: int) -> str:
    first_line = text.splitlines()[0] if text else ""
    return truncate_display(first_line, limit)


def _format_token_count(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def _get_mode_status_style(mode: str) -> str:
    """Read mode badge styles from CFG per call so live reconfiguration applies."""
    return {
        "normal": CFG.LLM_UI_STYLE_MODE_NORMAL,
        "accept_edits": CFG.LLM_UI_STYLE_MODE_ACCEPT_EDITS,
        "plan": CFG.LLM_UI_STYLE_MODE_PLAN,
        "yolo": CFG.LLM_UI_STYLE_MODE_YOLO,
        "custom": CFG.LLM_UI_STYLE_MODE_CUSTOM,
    }.get(mode, "")


def _format_bold_style(style: str) -> str:
    return f"{style} bold" if style else "bold"


def _center_formatted_line(
    fragments: "StyleAndTextTuples", total_cols: int
) -> "StyleAndTextTuples":
    # lazy: heavy third-party
    from prompt_toolkit.formatted_text.utils import fragment_list_width

    visible_width = fragment_list_width(fragments)
    padding = max(0, (total_cols - visible_width) // 2)
    trailing = max(0, total_cols - visible_width - padding)
    return [("", " " * padding), *fragments, ("", " " * trailing)]


def _join_fragment_lines(rows: "StyleAndTextTuples") -> "StyleAndTextTuples":
    """Join fragment rows with newlines without a trailing newline."""
    fragments: StyleAndTextTuples = []
    for row in rows:
        fragments.append(row)
        fragments.append(("", "\n"))
    return fragments[:-1]
