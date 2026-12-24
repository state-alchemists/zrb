"""The slash-command aliases a `BaseUI` accepts, read and written through its `UIConfig`."""

from __future__ import annotations

from zrb.llm.contracts.config.ui_config import UIConfig


def _create_alias_property(key: str, label: str) -> property:
    """A `list[str]` property backed by `UIConfig.{key}_commands`."""

    def getter(self: "BaseUICommandAliases") -> list[str]:
        return getattr(self._ui_config, f"{key}_commands")

    def setter(self: "BaseUICommandAliases", value: list[str]) -> None:
        setattr(self._ui_config, f"{key}_commands", value)

    getter.__doc__ = f"Get the list of {label} commands."
    return property(getter, setter)


class BaseUICommandAliases:
    """One property per slash command, holding the names that invoke it."""

    _ui_config: UIConfig

    exit_commands = _create_alias_property("exit", "exit")
    info_commands = _create_alias_property("info", "info/help")
    save_commands = _create_alias_property("save", "save")
    load_commands = _create_alias_property("load", "load")
    attach_commands = _create_alias_property("attach", "attach")
    redirect_output_commands = _create_alias_property(
        "redirect_output", "redirect output"
    )
    yolo_toggle_commands = _create_alias_property("yolo_toggle", "yolo toggle")
    sandbox_commands = _create_alias_property("sandbox", "sandbox toggle")
    judge_commands = _create_alias_property("judge", "judge toggle")
    set_model_commands = _create_alias_property("set_model", "set model")
    set_commands = _create_alias_property("set", "set")
    exec_commands = _create_alias_property("exec", "exec")
    summarize_commands = _create_alias_property("summarize", "summarize")
    btw_commands = _create_alias_property("btw", "`/btw` (side-question)")
    plan_commands = _create_alias_property("plan", "plan-mode-toggle")
    rewind_commands = _create_alias_property("rewind", "rewind/snapshot")
    copy_commands = _create_alias_property("copy", "copy-transcript")
    clear_commands = _create_alias_property("clear", "clear-session")
