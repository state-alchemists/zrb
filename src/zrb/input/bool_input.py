"""The true/false input.

Its default is resolved as a boolean attribute, so a template or a callable works
as well as a literal, and the strings it accepts are the shared conversion lists'
rather than a list of its own."""

import html

from zrb.attr.type import BoolAttr
from zrb.context.any_shared_context import AnySharedContext
from zrb.input.base_input import BaseInput
from zrb.util.attr import get_bool_attr
from zrb.util.string.conversion import FALSE_STRS, TRUE_STRS, to_boolean


class BoolInput(BaseInput):
    def __init__(
        self,
        name: str,
        description: str | None = None,
        prompt: str | None = None,
        default: BoolAttr = False,
        allow_empty: bool = False,
        allow_positional_parsing: bool = True,
        always_prompt: bool = True,
    ):
        super().__init__(
            name=name,
            description=description,
            prompt=prompt,
            default=default,
            allow_empty=allow_empty,
            allow_positional_parsing=allow_positional_parsing,
            always_prompt=always_prompt,
        )

    def to_html(self, shared_ctx: AnySharedContext) -> str:
        name = html.escape(self.name)
        description = html.escape(self.description)
        default = to_boolean(self.get_default_str(shared_ctx))
        selected_true = "selected" if default else ""
        selected_false = "selected" if not default else ""
        return "\n".join(
            [
                f'<select name="{name}" placeholder="{description}">',
                f'<option value="true" {selected_true}>true</option>',
                f'<option value="false" {selected_false}>false</option>',
                "</select>",
            ]
        )

    def get_default_str(self, shared_ctx: AnySharedContext) -> str:
        default_value = get_bool_attr(shared_ctx, self._default_value)
        # Match the lowercase <option> values emitted by to_html so the web UI
        # <select> can round-trip this value; str(bool) would be "True"/"False".
        return "true" if default_value else "false"

    def _parse_str_value(self, str_value: str) -> bool:
        return to_boolean(str_value)

    def _expected_value_description(self) -> str:
        # Derived from the lists `to_boolean` actually accepts, so the message
        # cannot promise a spelling the parser rejects or hide one it takes.
        accepted = ", ".join(TRUE_STRS + FALSE_STRS)
        return f"a boolean, one of: {accepted}"
