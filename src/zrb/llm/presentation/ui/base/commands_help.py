"""Help-panel content for `BaseUICommands`: command rows and keyboard shortcuts."""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.util.cli.terminal import get_terminal_size

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.base.ui import BaseUI

KEYBOARD_SHORTCUTS: list[tuple[str, str]] = [
    ("Ctrl+J", "Insert a newline (multi-line input)"),
    (
        "Ctrl+V / Alt+V",
        "Paste text or image from clipboard (Alt+V if your terminal captures Ctrl+V)",
    ),
    ("Shift+Tab", "Cycle mode: normal -> accept-edits -> plan"),
    ("Ctrl+K", "Toggle focus between input and output"),
    ("Esc", "Cancel running task or clear input"),
    ("Ctrl+Y", "Toggle YOLO mode"),
    ("Ctrl+O", "Expand/collapse tool call/thinking at cursor"),
    ("Ctrl+X", "Drop the queued message recalled with ↑"),
    ("Ctrl+G", "Send the queued messages into the running turn now"),
    ("Ctrl+C", "Copy selection, clear input, or exit"),
    ("↑ / ↓", "Navigate input history, or the queued messages it recalls"),
]


def get_command_help_entries(base_ui: "BaseUI") -> list[tuple[str, str]]:
    """One `(command, description)` row per configured command, customs last."""
    described_commands = [
        (base_ui.exit_commands, "Exit the application"),
        (base_ui.info_commands, "Show this help message"),
        (base_ui.attach_commands, "Attach file (usage: {cmd} <path>)"),
        (base_ui.save_commands, "Save conversation (usage: {cmd} <name>)"),
        (base_ui.load_commands, "Load conversation (usage: {cmd} <name>)"),
        (
            base_ui.rewind_commands,
            "List snapshots or restore one (usage: {cmd} [<n>|<sha>])",
        ),
        (
            base_ui.redirect_output_commands,
            "Copy last output to clipboard (bare), or save to file (usage: {cmd} <file>)",
        ),
        (
            base_ui.copy_commands,
            "Copy full transcript to clipboard (bare), or save to file (usage: {cmd} <file>)",
        ),
        (base_ui.summarize_commands, "Summarize conversation history"),
        (
            base_ui.clear_commands,
            "Start a new session; the previous one stays saved ({cmd})",
        ),
        (base_ui.yolo_toggle_commands, "Toggle YOLO mode"),
        (
            base_ui.sandbox_commands,
            "Toggle the tool sandbox on/off (usage: {cmd} [on|off])",
        ),
        (
            base_ui.judge_commands,
            "Toggle the shell judge on/off (usage: {cmd} [on|off])",
        ),
        (
            base_ui.set_model_commands,
            "Set model (usage: {cmd} <model-name>, {cmd} small <model-name>, {cmd} multimodal <model-name>)",
        ),
        (
            base_ui.set_commands,
            "Set a config value or live model (usage: {cmd} <name> <value>, e.g. {cmd} LLM_MODEL gpt-4o or {cmd} model gpt-4o)",
        ),
        (base_ui.exec_commands, "Execute shell command (usage: {cmd} <command>)"),
        (
            base_ui.btw_commands,
            "Ask a side question without saving to history (usage: {cmd} <question>)",
        ),
        (base_ui.plan_commands, "Toggle PLAN mode (read-only) on/off"),
    ]
    entries = [
        (tokens[0], description.replace("{cmd}", tokens[0]))
        for tokens, description in described_commands
        if tokens
    ]
    seen_descriptions: set[str] = set()
    for custom_command in base_ui.custom_commands:
        if custom_command.description in seen_descriptions:
            continue
        seen_descriptions.add(custom_command.description)
        entries.append((custom_command.command, custom_command.description))
    return entries


def get_default_help_width() -> int | None:
    """Terminal width for UIs that print straight to the terminal."""
    try:
        return get_terminal_size().columns
    except Exception:
        return None
