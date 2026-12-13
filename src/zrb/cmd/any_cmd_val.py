"""A command value that resolves itself against a task's context.

`to_str` is the whole contract: the context goes in and the command to run comes
out. `CmdTask` resolves its `cmd` through it, which is how a command can wait for
the inputs it is written in terms of."""

from abc import ABC, abstractmethod

from zrb.context.any_context import AnyContext


class AnyCmdVal(ABC):
    """A shell command resolved against a task context at run time."""

    @abstractmethod
    def to_str(self, ctx: AnyContext) -> str:
        """Resolve this value into the command string to execute."""
