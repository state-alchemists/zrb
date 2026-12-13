"""The session-wide context every task in a run reads.

It holds the resolved inputs, envs, leftover arguments, xcom queues, the session
log and the bound session, and it is where a template is rendered against those.
State that belongs to one task is `AnyContext`'s."""

from __future__ import annotations

import sys
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, TextIO

from zrb.dot_dict.dot_dict import DotDict
from zrb.util.pydantic_schema import PydanticInstanceSchemaMixin

if TYPE_CHECKING:
    from zrb.session import any_session


class AnySharedContext(PydanticInstanceSchemaMixin, ABC):
    """State one session shares across every task in it: resolved inputs,
    envs, xcom queues, the session-wide log, and template rendering."""

    @property
    @abstractmethod
    def is_web_mode(self) -> bool:
        """Whether the session is driven by the web UI rather than the CLI.

        Use it to skip prompts and terminal-only output.
        """

    @property
    @abstractmethod
    def is_tty(self) -> bool:
        """Whether output is attached to an interactive terminal.

        False when piped or redirected, so avoid colors and progress spinners.
        """

    @property
    @abstractmethod
    def input(self) -> DotDict:
        """Resolved input values, by input name.

        Also keyed in snake_case, so `ctx.input.project_name` reaches the input
        named `project-name`.
        """

    @property
    @abstractmethod
    def env(self) -> DotDict:
        """Environment variables visible to this session, by name."""

    @property
    @abstractmethod
    def args(self) -> list[Any]:
        """Positional CLI arguments left over after inputs were parsed."""

    @property
    @abstractmethod
    def xcom(self) -> DotDict:
        """Cross-task `Xcom` queues, keyed by task name."""

    @property
    @abstractmethod
    def shared_log(self) -> list[str]:
        """Every log line emitted in this session, across all tasks."""

    @property
    @abstractmethod
    def session(self) -> any_session.AnySession | None:
        """The session owning this context, once one is bound."""

    @abstractmethod
    def append_to_shared_log(self, message: str):
        """Append one line to the session-wide log."""

    @abstractmethod
    def set_session(self, session: any_session.AnySession):
        """Bind this context to `session`.

        Called by the execution layer during setup; task code should not need
        to call it.
        """

    @abstractmethod
    def get_logging_level(self) -> int:
        """The active logging level, e.g. `logging.DEBUG`/`INFO`/`WARNING`."""
        pass

    @abstractmethod
    def render(self, template: str) -> str:
        """Render *template* as an f-string against this context."""
        pass

    @abstractmethod
    def shared_print(
        self,
        *values: object,
        sep: str = " ",
        end: str = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
    ):
        """Print without any task prefix, and record the line in `shared_log`.

        Like the builtin `print`, but defaults to stderr to keep stdout clean.
        """
