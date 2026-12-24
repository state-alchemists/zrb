"""The slash-command aliases the chat input completes, and what each one says."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, fields

from zrb.llm.contracts.config.ui_config import UIConfig


@dataclass(frozen=True)
class CommandAliases:
    """A snapshot of `UIConfig`'s command lists, one field per command."""

    attach_commands: list[str]
    exit_commands: list[str]
    info_commands: list[str]
    save_commands: list[str]
    load_commands: list[str]
    rewind_commands: list[str]
    redirect_output_commands: list[str]
    summarize_commands: list[str]
    set_model_commands: list[str]
    set_commands: list[str]
    exec_commands: list[str]
    btw_commands: list[str]
    plan_commands: list[str]
    yolo_toggle_commands: list[str]
    sandbox_commands: list[str]
    judge_commands: list[str]
    copy_commands: list[str]
    clear_commands: list[str]

    @classmethod
    def from_config(cls, ui_config: UIConfig) -> CommandAliases:
        return cls(**{f.name: list(getattr(ui_config, f.name)) for f in fields(cls)})

    def list_names(self) -> list[str]:
        return [name for names, _ in self.list_groups() for name in names]

    def list_groups(self) -> list[tuple[list[str], str | Callable[[str], str]]]:
        """Each command list with the hint shown beside it, in display order."""
        return [
            (self.exit_commands, "Exit conversation"),
            (self.attach_commands, lambda cmd: f"Attach file (i.e., {cmd} <path>)"),
            (self.summarize_commands, "Summarize conversation"),
            (self.clear_commands, "Start a new session (the old one stays saved)"),
            (self.info_commands, "Show help"),
            (
                self.save_commands,
                lambda cmd: f"Save conversation (i.e., {cmd} <name>)",
            ),
            (
                self.load_commands,
                lambda cmd: f"Load conversation (i.e., {cmd} <name>)",
            ),
            (
                self.rewind_commands,
                lambda cmd: f"List or restore snapshots (i.e., {cmd} [<n>|<sha>])",
            ),
            (
                self.redirect_output_commands,
                lambda cmd: f"Save last response (i.e., {cmd} <file>)",
            ),
            (
                self.set_model_commands,
                lambda cmd: f"Set Model (i.e., {cmd} <model-name>)",
            ),
            (
                self.set_commands,
                lambda cmd: (
                    f"Set a config value or live model (i.e., {cmd} <name> <value>)"
                ),
            ),
            (
                self.exec_commands,
                lambda cmd: f"Execute CLI command (i.e., {cmd} <command>)",
            ),
            (
                self.btw_commands,
                lambda cmd: f"Ask side question (i.e., {cmd} <question>)",
            ),
            (self.plan_commands, "Toggle PLAN mode (read-only) on/off"),
            (self.yolo_toggle_commands, "Toggle YOLO mode (skip approval) on/off"),
            (self.sandbox_commands, "Toggle the tool sandbox on/off"),
            (self.judge_commands, "Toggle the shell judge on/off"),
            (
                self.copy_commands,
                lambda cmd: (
                    "Copy transcript to clipboard (bare) "
                    f"or to file (i.e., {cmd} <path>)"
                ),
            ),
        ]
