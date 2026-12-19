"""Redirect, copy, and attachment slash-command helpers for `BaseUI`."""

from __future__ import annotations

import os
import shlex
from typing import TYPE_CHECKING

from zrb.llm.contracts.util.attachment import get_media_type, get_oversized_by
from zrb.util.cli.style import stylize_error, stylize_muted

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.base.ui import BaseUI


class BaseUIExportCommands:
    """Handle `/redirect`, `/copy`, and `/attach` commands for `BaseUI`."""

    def __init__(self, base_ui: "BaseUI") -> None:
        self._base_ui = base_ui

    def last_ai_response(self) -> str:
        """Last AI response text: the live one, else the latest from history."""
        content = self._base_ui.display.last_output
        if content:
            return content
        try:
            messages = self._base_ui.history_manager.load(
                self._base_ui.conversation_session_name
            )
        except Exception:
            return ""
        # lazy: tests patch extract_last_response_text; hoisting bypasses the mock
        from zrb.llm.contracts.util.history_formatter import extract_last_response_text

        return extract_last_response_text(messages)

    def write_text_to_file(self, path: str, content: str) -> None:
        """Expand/absolutize `path`, create parent dirs, and write `content` verbatim."""
        expanded_path = os.path.abspath(os.path.expanduser(path))
        os.makedirs(os.path.dirname(expanded_path), exist_ok=True)
        with open(expanded_path, "w", encoding="utf-8") as f:
            f.write(content)

    def copy_to_clipboard_and_report(self, content: str, success_message: str) -> None:
        """Copy `content` to the clipboard, appending a success/failure line."""
        # lazy: tests patch clipboard.copy_text; hoisting bypasses the mock
        from zrb.util.clipboard import copy_text

        if copy_text(content):
            self._base_ui.append_to_output(stylize_muted(success_message))
        else:
            self._base_ui.append_to_output(
                stylize_error("\n  ❌ Failed to copy to clipboard.\n")
            )

    def is_redirect_handled(self, text: str) -> bool:
        text = text.strip()
        for cmd in self._base_ui.redirect_output_commands:
            if text.lower() == cmd.lower():
                content = self.last_ai_response()
                if not content:
                    self._base_ui.append_to_output(
                        stylize_error("\n  ❌ No AI response available to copy.\n")
                    )
                    return True
                self.copy_to_clipboard_and_report(
                    content, "\n  📋 Last output copied to clipboard.\n"
                )
                return True

            prefix = f"{cmd} "
            if text.lower().startswith(prefix):
                path = _parse_redirect_target(text[len(prefix) :])
                if path is None:
                    continue
                content = self.last_ai_response()
                if not content:
                    self._base_ui.append_to_output(
                        stylize_error("\n  ❌ No AI response available to redirect.\n")
                    )
                    return True
                try:
                    self.write_text_to_file(path, content)
                    self._base_ui.append_to_output(
                        stylize_muted(f"\n  📝 Last output redirected to: {path}\n")
                    )
                except Exception as e:
                    self._base_ui.append_to_output(
                        stylize_error(f"\n  ❌ Failed to redirect output: {e}\n")
                    )
                return True
        return False

    def is_copy_handled(self, text: str) -> bool:
        text = text.strip()
        for cmd in self._base_ui.copy_commands:
            if text.lower() == cmd.lower():
                try:
                    transcript = self._load_transcript("copy")
                    if transcript is not None:
                        self.copy_to_clipboard_and_report(
                            transcript, "\n  📋 Full transcript copied to clipboard.\n"
                        )
                except Exception as e:
                    self._base_ui.append_to_output(
                        stylize_error(f"\n  ❌ Failed to copy transcript: {e}\n")
                    )
                return True

            prefix = f"{cmd} "
            if text.lower().startswith(prefix):
                path = text[len(prefix) :].strip()
                if not path:
                    continue
                try:
                    transcript = self._load_transcript("save")
                    if transcript is not None:
                        self.write_text_to_file(path, transcript)
                        self._base_ui.append_to_output(
                            stylize_muted(f"\n  📝 Transcript saved to: {path}\n")
                        )
                except Exception as e:
                    self._base_ui.append_to_output(
                        stylize_error(f"\n  ❌ Failed to save transcript: {e}\n")
                    )
                return True
        return False

    def is_attach_handled(self, text: str) -> bool:
        text = text.strip()
        for cmd in self._base_ui.attach_commands:
            prefix = f"{cmd} "
            if text.lower().startswith(prefix):
                path = text[len(prefix) :].strip()
                self.submit_attachment(path)
                return True
        return False

    def submit_attachment(self, path: str) -> None:
        self._base_ui.append_to_output(stylize_muted(f"\n  🔢 Attach {path}...\n"))
        expanded_path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(expanded_path):
            self._base_ui.append_to_output(
                stylize_error(f"\n  ❌ File not found: {path}\n")
            )
            return
        if not get_media_type(expanded_path):
            self._base_ui.append_to_output(
                stylize_error(f"\n  ❌ Unsupported file type: {path}\n")
            )
            return
        oversized_by = get_oversized_by(expanded_path)
        if oversized_by is not None:
            actual, limit = oversized_by
            self._base_ui.append_to_output(
                stylize_error(
                    f"\n  ❌ File too large: {path} "
                    f"({actual} bytes, limit {limit} bytes)\n"
                )
            )
            return
        if expanded_path in self._base_ui.pending_attachments:
            self._base_ui.append_to_output(
                stylize_error(f"\n  📎 Already attached: {path}\n")
            )
            return
        self._base_ui.pending_attachments.append(expanded_path)
        self._base_ui.append_to_output(stylize_muted(f"\n  📎 Attached: {path}\n"))

    def _load_transcript(self, verb: str) -> str | None:
        messages = self._base_ui.history_manager.load(
            self._base_ui.conversation_session_name
        )
        if not messages:
            self._base_ui.append_to_output(
                stylize_error(f"\n  ❌ No conversation history to {verb}.\n")
            )
            return None
        # lazy: tests patch format_history_as_text; hoisting bypasses the mock
        from zrb.llm.contracts.util.history_formatter import format_history_as_text

        return format_history_as_text(messages, full=True)


def _parse_redirect_target(argument: str) -> str | None:
    """Return the single path a redirect names, or None when the line is prose."""
    argument = argument.strip()
    if not argument:
        return None
    try:
        # Windows paths use backslashes, which POSIX shlex reads as escapes.
        tokens = shlex.split(argument, posix=os.name != "nt")
    except ValueError:
        return None
    if len(tokens) != 1:
        return None
    return tokens[0].strip('"') if os.name == "nt" else tokens[0]
