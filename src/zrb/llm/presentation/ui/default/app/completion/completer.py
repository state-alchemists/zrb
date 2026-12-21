"""Completing what is typed into the chat input line.

Slash commands, their arguments, model names, and a path after ``@`` are matched
here, fuzzily where the list is long. What each argument offers is `args.py`'s,
and the history and file listings behind it are `caches.py`'s.
"""

import os
import re
from collections.abc import Callable, Iterable
from typing import Any

from prompt_toolkit.completion import (
    CompleteEvent,
    Completer,
    Completion,
    PathCompleter,
)
from prompt_toolkit.document import Document

from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.presentation.ui.default.app.completion.args import (
    complete_copy_arg,
    complete_exec_arg,
    complete_load_arg,
    complete_redirect_arg,
    complete_save_arg,
    complete_set_name_arg,
    complete_set_value_arg,
)
from zrb.llm.presentation.ui.default.app.completion.caches import (
    load_cmd_history,
    load_ollama_models,
    walk_recursive_files,
)
from zrb.util.match import fuzzy_match


class InputCompleter(Completer):
    def refresh_command_aliases(self, ui_config: UIConfig) -> None:
        """Refresh cached command aliases from `ui_config`."""
        self._attach_commands = list(ui_config.attach_commands)
        self._exit_commands = list(ui_config.exit_commands)
        self._info_commands = list(ui_config.info_commands)
        self._save_commands = list(ui_config.save_commands)
        self._load_commands = list(ui_config.load_commands)
        self._rewind_commands = list(ui_config.rewind_commands)
        self._redirect_output_commands = list(ui_config.redirect_output_commands)
        self._summarize_commands = list(ui_config.summarize_commands)
        self._set_model_commands = list(ui_config.set_model_commands)
        self._set_commands = list(ui_config.set_commands)
        self._exec_commands = list(ui_config.exec_commands)
        self._btw_commands = list(ui_config.btw_commands)
        self._plan_commands = list(ui_config.plan_commands)
        self._yolo_toggle_commands = list(ui_config.yolo_toggle_commands)
        self._sandbox_commands = list(ui_config.sandbox_commands)
        self._judge_commands = list(ui_config.judge_commands)
        self._copy_commands = list(ui_config.copy_commands)
        self._clear_commands = list(ui_config.clear_commands)

    def refresh_model_visibility(self, ui_config: UIConfig) -> None:
        """Refresh cached model-source visibility flags from `ui_config`."""
        self._show_ollama_models = ui_config.show_ollama_models
        self._show_pydantic_ai_models = ui_config.show_pydantic_ai_models

    def __init__(
        self,
        history_manager: AnyHistoryManager,
        ui_config: UIConfig,
        custom_commands: list[AnyCustomCommand] | None = None,
        custom_model_names: list[str] | None = None,
    ):
        # lazy: heavy third-party
        from pydantic_ai.models import known_model_names

        self._history_manager = history_manager
        self.refresh_command_aliases(ui_config)
        self._custom_commands = list(custom_commands or [])
        self._custom_model_names = list(custom_model_names or [])
        self.refresh_model_visibility(ui_config)

        try:
            self._known_models = list(known_model_names())
        except Exception:
            self._known_models = [
                "openai:gpt-5.6-luna",
                "openai:gpt-4o",
                "openai:gpt-4o-mini",
                "openai:gpt-4-turbo",
                "openai:gpt-3.5-turbo",
                "google-cloud:gemini-1.5-pro",
                "google-cloud:gemini-1.5-flash",
                "anthropic:claude-3-5-sonnet-latest",
                "mistral:mistral-large-latest",
                "ollama:llama3",
            ]
        self._path_completer = PathCompleter(expanduser=True)
        self._cmd_history = load_cmd_history()
        self._file_cache: dict[str, Any] = {}
        self._ollama_cache: dict[str, Any] = {}

    @property
    def cmd_history(self) -> list[str]:
        """Shell command history for completing `/exec` arguments."""
        return self._cmd_history

    @cmd_history.setter
    def cmd_history(self, value: list[str]) -> None:
        self._cmd_history = value

    @property
    def ollama_cache(self) -> dict[str, Any]:
        """The `{"models": [...], "time": ...}` Ollama-model completion cache."""
        return self._ollama_cache

    @ollama_cache.setter
    def ollama_cache(self, value: dict[str, Any]) -> None:
        self._ollama_cache = value

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        text_before_cursor = document.text_before_cursor.lstrip()
        word = document.get_word_before_cursor(WORD=True)

        if self._is_typing_command(text_before_cursor):
            parts = text_before_cursor.split()
            is_typing_command = len(parts) == 1 and not text_before_cursor.endswith(" ")
            is_typing_arg = (len(parts) == 1 and text_before_cursor.endswith(" ")) or (
                len(parts) >= 2
            )

            if is_typing_command:
                yield from self._get_command_completions(text_before_cursor, word)
            elif is_typing_arg:
                yield from self._get_argument_completions(
                    text_before_cursor, parts, complete_event
                )
            return

        # File completion with @ prefix
        if word.startswith("@"):
            path_part = word[1:]
            yield from self._get_file_completions(
                path_part,
                complete_event,
                only_files=False,
                display_meta="File Path",
            )

    def _get_all_command_names(self) -> list[str]:
        all_commands = (
            self._exit_commands
            + self._attach_commands
            + self._summarize_commands
            + self._info_commands
            + self._save_commands
            + self._load_commands
            + self._rewind_commands
            + self._redirect_output_commands
            + self._set_model_commands
            + self._set_commands
            + self._exec_commands
            + self._btw_commands
            + self._plan_commands
            + self._yolo_toggle_commands
            + self._sandbox_commands
            + self._judge_commands
            + self._copy_commands
            + self._clear_commands
        )
        return all_commands + [cc.command for cc in self._custom_commands]

    def _is_typing_command(self, text_before_cursor: str) -> bool:
        if not text_before_cursor:
            return False
        all_command_names = self._get_all_command_names()
        command_prefixes = {cmd[0] for cmd in all_command_names if cmd}
        return text_before_cursor[0] in command_prefixes

    def _yield_command_completions(
        self,
        commands: list[str],
        prefix: str,
        lower_word: str,
        word: str,
        display_meta: str | Callable[[str], str],
    ) -> Iterable[Completion]:
        for cmd in commands:
            if cmd.startswith(prefix) and cmd.lower().startswith(lower_word):
                meta = display_meta(cmd) if callable(display_meta) else display_meta
                yield Completion(
                    cmd,
                    start_position=-len(word),
                    display_meta=meta,
                )

    def _get_command_completions(
        self, text_before_cursor: str, word: str
    ) -> Iterable[Completion]:
        lower_word = word.lower()
        prefix = text_before_cursor[0]

        # (commands_list, display_meta) pairs in display order
        groups: list[tuple[list[str], str | Callable[[str], str]]] = [
            (self._exit_commands, "Exit conversation"),
            (
                self._attach_commands,
                lambda cmd: f"Attach file (i.e., {cmd} <path>)",
            ),
            (self._summarize_commands, "Summarize conversation"),
            (self._clear_commands, "Start a new session (the old one stays saved)"),
            (self._info_commands, "Show help"),
            (
                self._save_commands,
                lambda cmd: f"Save conversation (i.e., {cmd} <name>)",
            ),
            (
                self._load_commands,
                lambda cmd: f"Load conversation (i.e., {cmd} <name>)",
            ),
            (
                self._rewind_commands,
                lambda cmd: f"List or restore snapshots (i.e., {cmd} [<n>|<sha>])",
            ),
            (
                self._redirect_output_commands,
                lambda cmd: f"Save last response (i.e., {cmd} <file>)",
            ),
            (
                self._set_model_commands,
                lambda cmd: f"Set Model (i.e., {cmd} <model-name>)",
            ),
            (
                self._set_commands,
                lambda cmd: f"Set a config value or live model (i.e., {cmd} <name> <value>)",
            ),
            (
                self._exec_commands,
                lambda cmd: f"Execute CLI command (i.e., {cmd} <command>)",
            ),
            (
                self._btw_commands,
                lambda cmd: f"Ask side question (i.e., {cmd} <question>)",
            ),
            (self._plan_commands, "Toggle PLAN mode (read-only) on/off"),
            (self._yolo_toggle_commands, "Toggle YOLO mode (skip approval) on/off"),
            (self._sandbox_commands, "Toggle the tool sandbox on/off"),
            (self._judge_commands, "Toggle the shell judge on/off"),
            (
                self._copy_commands,
                lambda cmd: f"Copy transcript to clipboard (bare) or to file (i.e., {cmd} <path>)",
            ),
        ]
        for cmds, meta in groups:
            yield from self._yield_command_completions(
                cmds, prefix, lower_word, word, meta
            )

        for custom_cmd in self._custom_commands:
            if custom_cmd.command.startswith(
                prefix
            ) and custom_cmd.command.lower().startswith(lower_word):
                yield Completion(
                    custom_cmd.command,
                    start_position=-len(word),
                    display_meta=custom_cmd.description,
                )

    def _is_command(self, cmd: str, cmd_list: list[str]) -> bool:
        return cmd.lower() in [c.lower() for c in cmd_list]

    def _resolve_set_model_options(self) -> list[str]:
        """Build the model-name list for `/set-model` arg completion."""
        all_models = list(self._custom_model_names)
        if self._show_pydantic_ai_models:
            all_models.extend(self._known_models)
        if self._show_ollama_models:
            all_models.extend(load_ollama_models(self._ollama_cache))
        return all_models

    def _get_argument_completions(
        self, text_before_cursor: str, parts: list[str], complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        cmd = parts[0]
        arg_prefix = text_before_cursor[len(cmd) :].lstrip()

        for custom_cmd in self._custom_commands:
            if cmd == custom_cmd.command:
                yield from self._get_custom_command_arg_completions(
                    custom_cmd, parts, text_before_cursor, arg_prefix
                )
                return

        # Exec uses full text after the command (may contain spaces) for matching.
        if self._is_command(cmd, self._exec_commands):
            yield from complete_exec_arg(arg_prefix, self._cmd_history)
            return

        if self._is_command(cmd, self._set_model_commands):
            yield from self._get_model_argument_completions(text_before_cursor, parts)
            return

        if self._is_command(cmd, self._set_commands):
            yield from self._get_set_argument_completions(text_before_cursor, parts)
            return

        single_arg = self._single_token_arg(parts, text_before_cursor)
        if single_arg is None:
            return
        yield from self._get_single_token_arg_completions(
            cmd, single_arg, complete_event
        )

    def _get_custom_command_arg_completions(
        self,
        custom_cmd: AnyCustomCommand,
        parts: list[str],
        text_before_cursor: str,
        arg_prefix: str,
    ) -> Iterable[Completion]:
        single_arg = self._single_token_arg(parts, text_before_cursor)
        values = (
            [] if single_arg is None else custom_cmd.get_arg_completions(single_arg)
        )
        if not values:
            yield Completion(
                arg_prefix,
                start_position=-len(arg_prefix),
                display_meta=custom_cmd.description,
            )
            return
        meta = custom_cmd.args[0] if custom_cmd.args else None
        for value in values:
            yield Completion(
                value, start_position=-len(single_arg or ""), display_meta=meta
            )

    def _get_model_argument_completions(
        self, text_before_cursor: str, parts: list[str]
    ) -> Iterable[Completion]:
        # /model supports subcommands: /model <name>, /model small <name>, /model multimodal <name>
        model_options = self._resolve_set_model_options()
        if len(parts) == 1:
            # "/model " — suggest subcommands and model names
            yield Completion("small ", display_meta="Set small/fast model")
            yield Completion("multimodal ", display_meta="Set multimodal model")
            yield from self._get_fuzzy_completions(
                "", model_options, only_files=False, display_meta="Model Name"
            )
        elif len(parts) == 2:
            sub = parts[1].lower()
            if text_before_cursor.endswith(" "):
                # "/model small " or "/model multimodal " — complete model name
                yield from self._get_fuzzy_completions(
                    "", model_options, only_files=False, display_meta="Model Name"
                )
            else:
                # Completing first arg: subcommand or model name
                if "small".startswith(sub):
                    yield Completion(
                        "small ",
                        start_position=-len(parts[1]),
                        display_meta="Set small/fast model",
                    )
                if "multimodal".startswith(sub):
                    yield Completion(
                        "multimodal ",
                        start_position=-len(parts[1]),
                        display_meta="Set multimodal model",
                    )
                yield from self._get_fuzzy_completions(
                    parts[1],
                    model_options,
                    only_files=False,
                    display_meta="Model Name",
                )
        elif len(parts) == 3 and not text_before_cursor.endswith(" "):
            # "/model small gp" — completing model name after subcommand
            sub = parts[1].lower()
            if sub in ("small", "multimodal"):
                yield from self._get_fuzzy_completions(
                    parts[2],
                    model_options,
                    only_files=False,
                    display_meta="Model Name",
                )

    def _get_set_argument_completions(
        self, text_before_cursor: str, parts: list[str]
    ) -> Iterable[Completion]:
        # /set <name> <value>: first arg is a settable CFG name (or a live
        # model slot), second arg is a value hint for that name.
        if len(parts) == 1:
            # "/set " — complete the setting name.
            yield from complete_set_name_arg("")
            return
        name = parts[1]
        if len(parts) == 2 and not text_before_cursor.endswith(" "):
            # "/set LLM_MOD" — still completing the setting name.
            yield from complete_set_name_arg(parts[1])
            return
        arg_prefix = parts[2] if len(parts) >= 3 else ""
        yield from complete_set_value_arg(
            name, arg_prefix, self._resolve_set_model_options()
        )

    def _single_token_arg(
        self, parts: list[str], text_before_cursor: str
    ) -> str | None:
        """The pending single-token argument, or None if not in that position."""
        if len(parts) == 1 and text_before_cursor.endswith(" "):
            return ""
        if len(parts) == 2 and not text_before_cursor.endswith(" "):
            return parts[1]
        return None

    def _get_single_token_arg_completions(
        self, cmd: str, single_arg: str, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        dispatch: list[tuple[list[str], Callable[[], Iterable[Completion]]]] = [
            (
                self._save_commands,
                lambda: complete_save_arg(single_arg, self._history_manager),
            ),
            (
                self._redirect_output_commands,
                lambda: complete_redirect_arg(single_arg),
            ),
            (self._copy_commands, lambda: complete_copy_arg(single_arg)),
            (
                self._load_commands,
                lambda: complete_load_arg(single_arg, self._history_manager),
            ),
            (
                self._attach_commands,
                lambda: self._get_file_completions(
                    single_arg,
                    complete_event,
                    only_files=True,
                    display_meta="File Path",
                ),
            ),
        ]
        for cmd_list, completions_fn in dispatch:
            if self._is_command(cmd, cmd_list):
                yield from completions_fn()
                return

    def _get_file_completions(
        self,
        text: str,
        complete_event: CompleteEvent,
        only_files: bool = False,
        display_meta: str | None = None,
    ) -> Iterable[Completion]:
        # Path-style prefixes go to PathCompleter; otherwise fuzzy-match the
        # recursive walk, unless it hit the cap.
        if self._is_path_navigation(text):
            yield from self._get_path_completions(
                text, complete_event, only_files, display_meta=display_meta
            )
            return

        files = walk_recursive_files(
            ".", CFG.LLM_MAX_COMPLETION_FILES, self._file_cache
        )
        if len(files) < CFG.LLM_MAX_COMPLETION_FILES:
            yield from self._get_fuzzy_completions(
                text, files, only_files, display_meta=display_meta
            )
        else:
            yield from self._get_path_completions(
                text, complete_event, only_files, display_meta=display_meta
            )

    def _is_path_navigation(self, text: str) -> bool:
        # Windows drive paths ("C:\\", "C:/") and the bare "\\" root are path
        # prefixes too; on POSIX a leading backslash is an escape, not a root.
        if os.name == "nt" and (
            re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith("\\")
        ):
            return True
        return text.startswith(("/", ".", "~"))

    def _get_path_completions(
        self,
        text: str,
        complete_event: CompleteEvent,
        only_files: bool,
        display_meta: str | None = None,
    ) -> Iterable[Completion]:
        fake_document = Document(text=text, cursor_position=len(text))
        for c in self._path_completer.get_completions(fake_document, complete_event):
            # PathCompleter marks directories with "/" on every platform.
            if only_files and c.text.endswith(("/", os.sep)):
                continue
            if display_meta is not None:
                yield Completion(
                    text=c.text,
                    start_position=c.start_position,
                    display=c.display,
                    display_meta=display_meta,
                    style=c.style,
                    selected_style=c.selected_style,
                )
            else:
                yield c

    def _get_fuzzy_completions(
        self,
        text: str,
        files: list[str],
        only_files: bool,
        display_meta: str | None = None,
    ) -> Iterable[Completion]:
        matches = []
        for f in files:
            if only_files and f.endswith(os.sep):
                continue
            is_match, score = fuzzy_match(f, text)
            if is_match:
                matches.append((score, f))

        matches.sort(key=lambda x: x[0])

        for _, f in matches[:20]:
            yield Completion(f, start_position=-len(text), display_meta=display_meta)
