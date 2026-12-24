"""The property a `BaseUI` slash-command alias list is built from."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.base.ui import BaseUI


def create_alias_property(key: str, label: str) -> property:
    """A `list[str]` property backed by `self.ui_config.{key}_commands`."""

    def getter(self: BaseUI) -> list[str]:
        return getattr(self.ui_config, f"{key}_commands")

    def setter(self: BaseUI, value: list[str]) -> None:
        setattr(self.ui_config, f"{key}_commands", value)

    getter.__doc__ = f"Get the list of {label} commands."
    return property(getter, setter)
