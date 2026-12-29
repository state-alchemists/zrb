"""History-replay rendering for `BaseUI`: a resumed session renders through
the same paths as a live turn."""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.contracts.util.history_formatter import (
    format_args,
    format_timestamp,
    outcome_icon,
    render_user_prompt_content,
    truncate,
)
from zrb.llm.contracts.util.live_context_block import split_live_context
from zrb.llm.contracts.util.spoken import shown_text
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME, render_output_call
from zrb.llm.contracts.util.synthetic_part import is_synthetic_user_part
from zrb.llm.presentation.ui.base.user_echo import echo_user_message

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.base.ui import BaseUI


class BaseUIReplay:
    """Replay loaded `ModelMessage`s through the live-render paths."""

    def __init__(self, base_ui: "BaseUI") -> None:
        self._base_ui = base_ui

    def replay_history(self, messages: list) -> None:
        """Render loaded `ModelMessage`s the way a live conversation renders."""
        if not messages:
            return
        pending_tool_calls: dict[str, str] = {}
        announced_synthetic = False
        for msg in messages:
            kind = getattr(msg, "kind", None)
            timestamp = format_timestamp(getattr(msg, "timestamp", None))
            ts_display = f"{timestamp} " if timestamp else ""
            parts = getattr(msg, "parts", []) or []
            if kind == "request":
                parts, hidden = self._without_synthetic_parts(msg, parts)
                if hidden and not announced_synthetic:
                    self._base_ui.append_to_output(
                        "\n  🧠 Earlier turns were summarized to fit the window.\n",
                        kind="thinking",
                    )
                    announced_synthetic = True
                self._replay_request_parts(parts, timestamp, pending_tool_calls)
            elif kind == "response":
                self._base_ui.append_to_output(f"\n🤖 {ts_display}>>\n")
                self._replay_response_parts(parts, pending_tool_calls)

    def _without_synthetic_parts(self, msg: object, parts: list) -> tuple[list, bool]:
        """*parts* without the turns a compaction wrote, and whether any went.

        A summary and the kept tail are what the model was handed, not what the
        user typed. Replaying them prints the handover as though the person had
        pasted it — on a compacted session, most of the transcript.
        """
        kept = [part for part in parts if not is_synthetic_user_part(part, msg)]
        return kept, len(kept) != len(parts)

    def _replay_request_parts(
        self,
        parts: list,
        message_timestamp: str,
        pending_tool_calls: dict[str, str],
    ) -> None:
        """Render parts of a replayed ModelRequest (user/tool-return/retry)."""
        for part in parts:
            pkind = getattr(part, "part_kind", None)
            if pkind == "tool-return":
                # The output call's return is the tool's acknowledgement, not the
                # answer; a live screen hides it, and so does a reload.
                if getattr(part, "tool_name", None) != OUTPUT_TOOL_NAME:
                    self._replay_tool_return(part, pending_tool_calls)
            elif pkind == "user-prompt":
                # Multimodal content is a list of text and attachment items;
                # `str()` on it would paste the attachment's bytes and the
                # repr of every part into the transcript.
                part_timestamp = (
                    format_timestamp(getattr(part, "timestamp", None))
                    or message_timestamp
                )
                ts_display = f"{part_timestamp} " if part_timestamp else ""
                content, live_context = split_live_context(
                    render_user_prompt_content(getattr(part, "content", ""))
                )
                echo_user_message(
                    self._base_ui.append_to_output,
                    self._base_ui.display.append_markdown,
                    header=f"\n💬 {ts_display}>> ",
                    body=content.strip(),
                )
                if live_context:
                    self._base_ui.append_to_output(
                        f"\n  🌐 {truncate(live_context, 500)}\n",
                        kind="live_context",
                    )
            elif pkind in ("retry-prompt", "retry-feedback"):
                # `retry-prompt` is the deprecated part, kept so history written
                # before pydantic-ai 2.60 still replays.
                content = str(getattr(part, "content", "") or "")
                self._base_ui.append_to_output(
                    f"\n  🔄 Retry: {truncate(content, 200)}\n",
                    kind="tool_call",
                )
            # system-prompt parts are skipped during replay

    def _replay_response_parts(
        self,
        parts: list,
        pending_tool_calls: dict[str, str],
    ) -> None:
        """Render parts of a replayed ModelResponse (thinking/text/tool-call)."""
        for part in parts:
            pkind = getattr(part, "part_kind", None)
            if pkind == "thinking":
                content = str(getattr(part, "content", "") or "")
                if content.strip():
                    self._base_ui.append_to_output(
                        f"  💭 {truncate(content, 500)}", kind="thinking"
                    )
            elif pkind == "text":
                content = str(getattr(part, "content", "") or "")
                if content.strip():
                    self._base_ui.append_to_output("\n")
                    # History keeps the markers, because the stop hook reads the
                    # same text for speech; a replayed reply is a screen, and a
                    # screen of run prose takes the run's column.
                    self._base_ui.display.append_answer(shown_text(content))
            elif pkind == "tool-call":
                answer = self._replay_answer_text(part)
                if answer is None:
                    self._replay_tool_call(part, pending_tool_calls)
                elif answer:
                    self._base_ui.append_to_output("\n")
                    self._base_ui.display.append_answer(answer)

    def _replay_answer_text(self, part) -> str | None:
        """The answer a stored output call carries; None when it is not one."""
        if getattr(part, "tool_name", None) != OUTPUT_TOOL_NAME:
            return None
        return render_output_call(getattr(part, "args", None))

    def _replay_tool_call(self, part, pending_tool_calls: dict[str, str]) -> None:
        """Render a single replayed tool call."""
        tool_name = getattr(part, "tool_name", None) or "unknown"
        tool_call_id = getattr(part, "tool_call_id", None) or "?"
        args_str = format_args(getattr(part, "args", None))
        if tool_call_id and tool_name:
            pending_tool_calls[tool_call_id] = tool_name
        self._base_ui.append_to_output(
            f"  🧰 {tool_call_id} | {tool_name} {args_str}", kind="tool_call"
        )

    def _replay_tool_return(self, part, pending_tool_calls: dict[str, str]) -> None:
        """Render a single replayed tool return."""
        tool_call_id = getattr(part, "tool_call_id", None) or "?"
        tool_name = (
            getattr(part, "tool_name", None)
            or pending_tool_calls.get(tool_call_id)
            or "unknown"
        )
        outcome = getattr(part, "outcome", "success")
        # Shared with the history formatter, so a reloaded transcript and a live
        # one cannot disagree about what a retried call looked like.
        status_icon = outcome_icon(outcome)
        content = str(getattr(part, "content", "") or "")
        self._base_ui.append_to_output(
            f"\n  🔠 {tool_call_id} | {tool_name} {status_icon}",
            kind="tool_call",
        )
        body = truncate(content, 200)
        if body.strip():
            for line in body.split("\n")[:3]:
                self._base_ui.append_to_output(f"    {line}", kind="tool_call")
