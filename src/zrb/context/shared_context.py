"""The shared context a session hands to every task it runs.

Inputs, envs, arguments and xcom queues are one dict each here, the session log
is one list, and `render_template` resolves an f-string against all of them. The
task-scoped view on top of it is `Context`."""

from __future__ import annotations

import datetime
import sys
from typing import TYPE_CHECKING, Any, TextIO

from zrb.config.config import CFG
from zrb.context.any_shared_context import AnySharedContext
from zrb.context.print_fn import PrintFn
from zrb.dot_dict.dot_dict import DotDict
from zrb.util.cli.terminal import is_real_console
from zrb.util.string.conversion import (
    double_quote,
    to_boolean,
    to_camel_case,
    to_human_case,
    to_kebab_case,
    to_pascal_case,
    to_snake_case,
)
from zrb.util.string.format import fstring_format
from zrb.xcom.xcom import Xcom

if TYPE_CHECKING:
    from zrb.session.any_session import AnySession


def render_template(template: str, ctx: AnySharedContext) -> str:
    """Render *template* as an f-string against *ctx*.

    One set of helper names serves both contexts: `SharedContext.render` passes
    itself for input and env defaults, which are resolved before a task context
    exists, and `Context.render` passes the task context so `{ctx.env...}` sees
    the task's own envs.
    """
    return fstring_format(
        template=template,
        data={
            "ctx": ctx,
            "datetime": datetime,
            "to_boolean": to_boolean,
            "to_camel_case": to_camel_case,
            "to_human_case": to_human_case,
            "to_kebab_case": to_kebab_case,
            "to_pascal_case": to_pascal_case,
            "to_snake_case": to_snake_case,
            "double_quote": double_quote,
        },
    )


class SharedContext(AnySharedContext):
    def __init__(
        self,
        input: dict[str, Any] | None = None,
        args: list[Any] | None = None,
        env: dict[str, str] | None = None,
        xcom: dict[str, Xcom] | None = None,
        logging_level: int | None = None,
        is_web_mode: bool = False,
        print_fn: PrintFn | None = None,
    ):
        """Build the session-wide context shared by every task in a run.

        Args:
            input: Initial input values by name. Inputs resolved later are added
                to this.
            args: Positional CLI arguments left after inputs were parsed.
            env: Initial environment variables by name.
            xcom: Pre-seeded cross-task queues by task name. Missing entries are
                created on demand.
            logging_level: Standard `logging` level for this session. Defaults to
                the level from config.
            is_web_mode: Whether the session is driven by the web UI, which
                suppresses terminal prompts.
            print_fn: Callable receiving output lines. Defaults to printing to
                stderr.
        """
        self.__logging_level = logging_level
        self._input = DotDict(input if input is not None else {})
        self._args = list(args) if args is not None else []
        self._env = DotDict(env if env is not None else {})
        self._xcom = DotDict(xcom if xcom is not None else {})
        self._session: AnySession | None = None
        self._log = []
        self._is_web_mode = is_web_mode
        self._print_fn = print_fn if print_fn is not None else print

    def __repr__(self):
        class_name = self.__class__.__name__
        return f"<{class_name}>"

    @property
    def is_web_mode(self) -> bool:
        return self._is_web_mode

    @property
    def is_tty(self) -> bool:
        try:
            return sys.stdin.isatty() and is_real_console(sys.stdin)
        except Exception:
            return False

    @property
    def input(self) -> DotDict:
        return self._input

    @property
    def env(self) -> DotDict:
        return self._env

    @property
    def args(self) -> list[Any]:
        return self._args

    @property
    def xcom(self) -> DotDict:
        return self._xcom

    @property
    def shared_log(self) -> list[str]:
        return self._log

    @property
    def session(self) -> AnySession | None:
        return self._session

    def append_to_shared_log(self, message: str):
        self._log.append(message)
        session = self.session
        if session is not None:
            session_parent: AnySession | None = session.parent
            if session_parent is not None:
                session_parent.shared_ctx.append_to_shared_log(message)

    def set_session(self, session: AnySession):
        self._session = session

    def get_logging_level(self) -> int:
        if self.__logging_level is None:
            return CFG.LOGGING_LEVEL
        return self.__logging_level

    def render(self, template: str) -> str:
        return render_template(template, self)

    def shared_print(
        self,
        *values: object,
        sep: str = " ",
        end: str = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
    ):
        return self._print_fn(*values, sep=sep, end=end, file=file, flush=flush)
