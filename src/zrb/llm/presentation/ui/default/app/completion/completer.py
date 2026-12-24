"""Completing what is typed into the chat input line.

Slash commands, their arguments, model names, and a path after ``@`` are matched
here. The alias lists are `command_aliases.py`'s, what each argument offers is
`args.py`'s, files are `file_completion.py`'s, and the history and listings
behind them are `caches.py`'s.
"""

from collections.abc import Iterable
from typing import Any

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document

from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.presentation.ui.default.app.completion.args import (
    complete_copy_arg,
    complete_exec_arg,
    complete_load_arg,
    complete_model_arg,
    complete_redirect_arg,
    complete_save_arg,
    complete_set_arg,
)
from zrb.llm.presentation.ui.default.app.completion.caches import (
    load_cmd_history,
    load_ollama_models,
)
from zrb.llm.presentation.ui.default.app.completion.command_aliases import (
    CommandAliases,
)
from zrb.llm.presentation.ui.default.app.completion.file_completion import (
    FileCompleter,
)

_FALLBACK_MODEL_NAMES = [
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


class InputCompleter(Completer):
    def __init__(
        self,
        history_manager: AnyHistoryManager,
        ui_config: UIConfig,
        custom_commands: list[AnyCustomCommand] | None = None,
        custom_model_names: list[str] | None = None,
    ):
        self._history_manager = history_manager
        self.refresh_command_aliases(ui_config)
        self._custom_commands = list(custom_commands or [])
        self._custom_model_names = list(custom_model_names or [])
        self.refresh_model_visibility(ui_config)
        self._known_models = _load_known_model_names()
        self._file_completer = FileCompleter()
        self._cmd_history = load_cmd_history()
        self._ollama_cache: dict[str, Any] = {}

    def refresh_command_aliases(self, ui_config: UIConfig) -> None:
        """Refresh cached command aliases from `ui_config`."""
        self._aliases = CommandAliases.from_config(ui_config)

    def refresh_model_visibility(self, ui_config: UIConfig) -> None:
        """Refresh cached model-source visibility flags from `ui_config`."""
        self._show_ollama_models = ui_config.show_ollama_models
        self._show_pydantic_ai_models = ui_config.show_pydantic_ai_models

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
            if len(parts) == 1 and not text_before_cursor.endswith(" "):
                yield from self._complete_command_name(text_before_cursor, word)
            else:
                yield from self._complete_argument(
                    text_before_cursor, parts, complete_event
                )
        elif word.startswith("@"):
            yield from self._file_completer.complete(
                word[1:], complete_event, only_files=False, display_meta="File Path"
            )

    def _is_typing_command(self, text_before_cursor: str) -> bool:
        if not text_before_cursor:
            return False
        command_prefixes = {name[0] for name in self._list_command_names() if name}
        return text_before_cursor[0] in command_prefixes

    def _list_command_names(self) -> list[str]:
        custom_names = [custom.command for custom in self._custom_commands]
        return self._aliases.list_names() + custom_names

    def _complete_command_name(
        self, text_before_cursor: str, word: str
    ) -> Iterable[Completion]:
        prefix = text_before_cursor[0]
        for commands, meta in self._aliases.list_groups():
            for cmd in commands:
                if _is_command_match(cmd, prefix, word):
                    display_meta = meta(cmd) if callable(meta) else meta
                    yield Completion(
                        cmd, start_position=-len(word), display_meta=display_meta
                    )
        for custom_command in self._custom_commands:
            if _is_command_match(custom_command.command, prefix, word):
                yield Completion(
                    custom_command.command,
                    start_position=-len(word),
                    display_meta=custom_command.description,
                )

    def _complete_argument(
        self, text_before_cursor: str, parts: list[str], complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        cmd = parts[0]
        arg_prefix = text_before_cursor[len(cmd) :].lstrip()
        aliases = self._aliases

        for custom_command in self._custom_commands:
            if cmd == custom_command.command:
                yield from self._complete_custom_command_arg(
                    custom_command, parts, text_before_cursor, arg_prefix
                )
                return
        # Exec matches against the full text after the command, spaces included.
        if _is_alias(cmd, aliases.exec_commands):
            yield from complete_exec_arg(arg_prefix, self._cmd_history)
        elif _is_alias(cmd, aliases.set_model_commands):
            yield from complete_model_arg(
                text_before_cursor, parts, self._list_model_options
            )
        elif _is_alias(cmd, aliases.set_commands):
            yield from complete_set_arg(
                text_before_cursor, parts, self._list_model_options
            )
        else:
            single_arg = _get_single_token_arg(parts, text_before_cursor)
            if single_arg is not None:
                yield from self._complete_single_token_arg(
                    cmd, single_arg, complete_event
                )

    def _complete_custom_command_arg(
        self,
        custom_command: AnyCustomCommand,
        parts: list[str],
        text_before_cursor: str,
        arg_prefix: str,
    ) -> Iterable[Completion]:
        single_arg = _get_single_token_arg(parts, text_before_cursor)
        values = (
            [] if single_arg is None else custom_command.get_arg_completions(single_arg)
        )
        if not values:
            yield Completion(
                arg_prefix,
                start_position=-len(arg_prefix),
                display_meta=custom_command.description,
            )
            return
        meta = custom_command.args[0] if custom_command.args else None
        for value in values:
            yield Completion(
                value, start_position=-len(single_arg or ""), display_meta=meta
            )

    def _complete_single_token_arg(
        self, cmd: str, single_arg: str, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        aliases = self._aliases
        if _is_alias(cmd, aliases.save_commands):
            yield from complete_save_arg(single_arg, self._history_manager)
        elif _is_alias(cmd, aliases.redirect_output_commands):
            yield from complete_redirect_arg(single_arg)
        elif _is_alias(cmd, aliases.copy_commands):
            yield from complete_copy_arg(single_arg)
        elif _is_alias(cmd, aliases.load_commands):
            yield from complete_load_arg(single_arg, self._history_manager)
        elif _is_alias(cmd, aliases.attach_commands):
            yield from self._file_completer.complete(
                single_arg, complete_event, only_files=True, display_meta="File Path"
            )

    def _list_model_options(self) -> list[str]:
        model_names = list(self._custom_model_names)
        if self._show_pydantic_ai_models:
            model_names.extend(self._known_models)
        if self._show_ollama_models:
            model_names.extend(load_ollama_models(self._ollama_cache))
        return model_names


def _is_command_match(cmd: str, prefix: str, word: str) -> bool:
    return cmd.startswith(prefix) and cmd.lower().startswith(word.lower())


def _get_single_token_arg(parts: list[str], text_before_cursor: str) -> str | None:
    """The pending single-token argument, or None if not in that position."""
    if len(parts) == 1 and text_before_cursor.endswith(" "):
        return ""
    if len(parts) == 2 and not text_before_cursor.endswith(" "):
        return parts[1]
    return None


def _is_alias(cmd: str, aliases: list[str]) -> bool:
    return cmd.lower() in [alias.lower() for alias in aliases]


def _load_known_model_names() -> list[str]:
    # lazy: heavy third-party
    from pydantic_ai.models import known_model_names

    try:
        return list(known_model_names())
    except Exception:
        return list(_FALLBACK_MODEL_NAMES)
