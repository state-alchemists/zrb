"""The Shell tool: one command, the process it keeps, and the output it shows.

The package splits the job by path: `run` owns the public tool, `process` starts,
waits for and stops the command, `output` renders the live line and the report
the model reads back, and `suggestion` picks the next step it is told to take. The package re-exports the public names callers
import from `zrb.llm.capabilities.tool.shell.command`.
"""

from zrb.llm.capabilities.tool.shell.command.process import (
    MOVE_CUT,
    MOVE_TIMEOUT,
    start_process,
)
from zrb.llm.capabilities.tool.shell.command.run import run_shell_command

__all__ = [
    "MOVE_CUT",
    "MOVE_TIMEOUT",
    "run_shell_command",
    "start_process",
]
