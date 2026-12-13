"""An input whose value must be one of a fixed list.

A typed answer is matched against the options rather than accepted as it stands,
and a value written from code is refused when it falls outside the list, so the
two paths agree."""

import html
from typing import TYPE_CHECKING, Any

from zrb.attr.type import StrAttr, StrListAttr
from zrb.context.any_shared_context import AnySharedContext
from zrb.input.base_input import BaseInput
from zrb.util.attr import get_str_list_attr
from zrb.util.match import fuzzy_match

if TYPE_CHECKING:
    from prompt_toolkit.completion import Completer


class OptionInput(BaseInput):
    def __init__(
        self,
        name: str,
        description: str | None = None,
        prompt: str | None = None,
        options: StrListAttr | None = None,
        default: StrAttr = "",
        allow_empty: bool = False,
        allow_positional_parsing: bool = True,
        always_prompt: bool = True,
    ):
        """Define an input restricted to a fixed set of choices.

        Args:
            options: The allowed values, or a callable returning them. Each value
                may be a `Tpl` rendered against the context.

        Every other parameter is `BaseInput`'s and behaves identically.
        """
        super().__init__(
            name=name,
            description=description,
            prompt=prompt,
            default=default,
            allow_empty=allow_empty,
            allow_positional_parsing=allow_positional_parsing,
            always_prompt=always_prompt,
        )
        self._options: StrListAttr = options if options is not None else []

    def to_html(self, shared_ctx: AnySharedContext) -> str:
        name = html.escape(self.name)
        description = html.escape(self.description)
        default = self.get_default_str(shared_ctx)
        lines = [f'<select name="{name}" placeholder="{description}">']
        for value in get_str_list_attr(shared_ctx, self._options):
            selected = "selected" if value == default else ""
            escaped_value = html.escape(value)
            lines.append(
                f'<option value="{escaped_value}" {selected}>{escaped_value}</option>'
            )
        lines.append("</select>")
        return "\n".join(lines)

    def update_shared_context(
        self,
        shared_ctx: AnySharedContext,
        str_value: str | None = None,
        value: Any = None,
    ):
        """Store the value, rejecting one outside `options` as the prompt does."""
        options = get_str_list_attr(shared_ctx, self._options)
        candidate = str_value if value is None else value
        if options and candidate not in (None, "") and candidate not in options:
            raise ValueError(
                f"Invalid value for input '{self.name}': {candidate!r}. "
                f"Choose one of: {', '.join(options)}."
            )
        super().update_shared_context(shared_ctx, str_value=str_value, value=value)

    def _prompt_cli_str(self, shared_ctx: AnySharedContext) -> str:
        prompt_message = self.prompt_message
        default_value = self.get_default_str(shared_ctx)
        options = get_str_list_attr(shared_ctx, self._options)
        option_str = ", ".join(options)
        if default_value != "":
            prompt_message = f"{prompt_message} ({option_str}) [{default_value}]"
        value = self._get_value_from_user_input(
            shared_ctx, prompt_message, options
        ).strip()
        if value != "" and value not in options:
            value = self._prompt_cli_str(shared_ctx)
        if value == "":
            value = default_value
        return value.strip()

    def _get_value_from_user_input(
        self, shared_ctx: AnySharedContext, prompt_message: str, options: list[str]
    ) -> str:
        # lazy: heavy third-party
        from prompt_toolkit import PromptSession

        if shared_ctx.is_tty:
            reader: "PromptSession[str]" = PromptSession()
            option_completer = self._get_option_completer(options)
            return reader.prompt(f"{prompt_message}: ", completer=option_completer)
        return input(f"{prompt_message}: ")

    def _get_option_completer(self, options: list[str]) -> "Completer":
        # lazy: heavy third-party
        from prompt_toolkit.completion import CompleteEvent, Completer, Completion
        from prompt_toolkit.document import Document

        class OptionCompleter(Completer):
            def __init__(self, options: list[str]):
                self._options = options

            def get_completions(
                self, document: Document, complete_event: CompleteEvent
            ):
                search_pattern = document.get_word_before_cursor(WORD=True)
                candidates: list[tuple[float, str]] = []
                for option in self._options:
                    matched, score = fuzzy_match(option, search_pattern)
                    if matched:
                        candidates.append((score, option))
                candidates.sort(key=lambda x: (x[0], x[1]))
                for _, option in candidates:
                    yield Completion(option, start_position=-len(search_pattern))

        return OptionCompleter(options)
