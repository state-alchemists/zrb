"""The decimal-number input.

The default is resolved as a float attribute, so a template or a callable is as
good as a literal. Whole numbers are `IntInput`'s."""

import html

from zrb.attr.type import FloatAttr
from zrb.context.any_shared_context import AnySharedContext
from zrb.input.base_input import BaseInput
from zrb.util.attr import get_float_attr


class FloatInput(BaseInput):
    def __init__(
        self,
        name: str,
        description: str | None = None,
        prompt: str | None = None,
        default: FloatAttr = 0.0,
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
        default = html.escape(self.get_default_str(shared_ctx))
        return f'<input type="number" name="{name}" placeholder="{description}" value="{default}" step="any" />'  # noqa

    def get_default_str(self, shared_ctx: AnySharedContext) -> str:
        default_value = get_float_attr(shared_ctx, self._default_value)
        return f"{default_value}"

    def _parse_str_value(self, str_value: str) -> float:
        return float(str_value)

    def _expected_value_description(self) -> str:
        return "a number, e.g. 4.2"
