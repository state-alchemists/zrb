"""Background shell handles: the process-scoped registry and the monitor tool."""

from zrb.llm.capabilities.tool.shell.background.registry import (
    BackgroundProcessRow,
    FinishedBackgroundProcessRow,
    get_shell_background_registry,
)
from zrb.llm.capabilities.tool.shell.background.tool import create_monitor_process_tool

__all__ = [
    "BackgroundProcessRow",
    "FinishedBackgroundProcessRow",
    "create_monitor_process_tool",
    "get_shell_background_registry",
]
