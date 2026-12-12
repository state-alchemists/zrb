"""The shell command package re-exports the tool and its process starter."""

import zrb.llm.capabilities.tool.shell.command as command
from zrb.llm.capabilities.permission import Capability, tool_capability
from zrb.llm.capabilities.tool.shell.command.process import start_process


def test_the_package_reexports_the_public_names():
    assert command.start_process is start_process
    assert command.run_shell_command.__name__ == "Shell"


def test_the_tool_keeps_the_capability_it_is_tagged_with():
    assert tool_capability(command.run_shell_command) is Capability.EXECUTE
