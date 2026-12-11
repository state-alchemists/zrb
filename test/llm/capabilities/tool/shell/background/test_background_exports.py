"""The background package re-exports the names its callers import."""

from zrb.llm.capabilities.tool.shell import (
    create_monitor_process_tool as shell_create_monitor_process_tool,
)
from zrb.llm.capabilities.tool.shell import (
    get_shell_background_registry as shell_get_shell_background_registry,
)
from zrb.llm.capabilities.tool.shell.background import (
    BackgroundProcessRow,
    FinishedBackgroundProcessRow,
    create_monitor_process_tool,
    get_shell_background_registry,
)


def test_the_package_reexports_the_shell_names():
    assert create_monitor_process_tool is shell_create_monitor_process_tool
    assert get_shell_background_registry is shell_get_shell_background_registry


def test_the_package_holds_one_process_scoped_registry():
    assert get_shell_background_registry() is get_shell_background_registry()


def test_the_row_types_name_what_the_live_context_reads():
    assert list(BackgroundProcessRow.__annotations__) == [
        "handle",
        "description",
        "returncode",
        "seconds",
    ]
    assert list(FinishedBackgroundProcessRow.__annotations__) == [
        "handle",
        "returncode",
        "seconds",
        "output_tail",
    ]
