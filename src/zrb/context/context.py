"""The concrete context a task's action is given.

`Context` wraps its session's shared context and adds the task's name, colour and
icon to each line it prints, its own env overlay, and the attempt counter. The
stores it reads through, and the rendering, stay in the shared context."""

from __future__ import annotations

import datetime
import logging
import sys
from typing import TYPE_CHECKING, Any, TextIO

from zrb.context.any_context import AnyContext
from zrb.context.any_shared_context import AnySharedContext
from zrb.context.shared_context import render_template
from zrb.dot_dict.dot_dict import DotDict
from zrb.util.cli.style import (
    remove_style,
    stylize,
    stylize_error,
    stylize_log,
    stylize_warning,
)
from zrb.util.string.conversion import to_boolean

if TYPE_CHECKING:
    from zrb.session.any_session import AnySession


class Context(AnyContext):
    def __init__(
        self, shared_ctx: AnySharedContext, task_name: str, color: int, icon: str
    ):
        """Build a task-scoped view of a session.

        Usually obtained from `task.get_ctx(session)` rather than constructed
        directly.

        Args:
            shared_ctx: Session-wide context this one reads inputs and envs from.
            task_name: Name of the owning task, used to prefix its log lines.
            color: 8-bit ANSI color code for that prefix.
            icon: Glyph shown beside the prefix.
        """
        self._shared_ctx = shared_ctx
        self._env = shared_ctx.env.copy()
        self._task_name = task_name
        self._color = color
        self._icon = icon
        self._attempt = 0
        self._max_attempt = 0

    def __repr__(self):
        class_name = self.__class__.__name__
        return f"<{class_name} shared_ctx={self._shared_ctx}>"

    @property
    def is_web_mode(self) -> bool:
        return self._shared_ctx.is_web_mode

    @property
    def is_tty(self) -> bool:
        return self._shared_ctx.is_tty

    @property
    def input(self) -> DotDict:
        return self._shared_ctx.input

    @property
    def env(self) -> DotDict:
        return self._env

    @property
    def args(self) -> list[Any]:
        return self._shared_ctx.args

    @property
    def xcom(self) -> DotDict:
        return self._shared_ctx.xcom

    @property
    def shared_log(self) -> list[str]:
        return self._shared_ctx.shared_log

    @property
    def session(self) -> AnySession | None:
        return self._shared_ctx.session

    def update_task_env(self, task_env: dict[str, str]):
        self._env.update(task_env)

    def append_to_shared_log(self, message: str):
        self._shared_ctx.append_to_shared_log(message)

    def set_session(self, session: AnySession):
        self._shared_ctx.set_session(session)

    @property
    def attempt(self) -> int:
        return self._attempt

    def set_attempt(self, attempt: int):
        self._attempt = attempt

    def set_max_attempt(self, max_attempt: int):
        self._max_attempt = max_attempt

    def get_logging_level(self) -> int:
        return self._shared_ctx.get_logging_level()

    def render(self, template: str) -> str:
        """Render *template* against this task's context.

        Unlike `SharedContext.render`, the helper data binds `ctx` to the task
        context, so a `Tpl` reaches `ctx.env` after the task's own `Env` values
        were applied there.
        """
        return render_template(template, self)

    def render_bool(self, template: str | bool) -> bool:
        if isinstance(template, bool):
            return template
        return to_boolean(self.render(template))

    def render_int(self, template: str | int) -> int:
        if isinstance(template, int):
            return template
        return int(self.render(template))

    def render_float(self, template: str | float) -> float:
        if isinstance(template, float) or isinstance(template, int):
            return template
        return float(self.render(template))

    def shared_print(
        self,
        *values: object,
        sep: str = " ",
        end: str = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
    ):
        return self._shared_ctx.shared_print(
            *values, sep=sep, end=end, file=file, flush=flush
        )

    def print(
        self,
        *values: object,
        sep: str | None = " ",
        end: str | None = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
        plain: bool = False,
    ):
        if sep is None:
            sep = " "
        if end is None:
            end = "\n"
        message = sep.join([f"{value}" for value in values])
        if plain:
            self.shared_print(message, sep=sep, end=end, file=file, flush=flush)
            self.append_to_shared_log(remove_style(f"{message}{end}"))
            return
        prefix = self._create_line_prefix()
        self.append_to_shared_log(remove_style(f"{prefix} {message}{end}"))
        stylized_prefix = stylize(prefix, color=self._color)
        self.shared_print(
            f"{stylized_prefix} {message}", sep=sep, end=end, file=file, flush=flush
        )

    def print_err(
        self,
        *values: object,
        sep: str | None = " ",
        end: str | None = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
        plain: bool = False,
    ):
        self.print(*values, sep=sep, end=end, file=file, flush=flush, plain=plain)

    def log_debug(
        self,
        *values: object,
        sep: str | None = " ",
        end: str | None = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
    ):
        self._log(
            logging.DEBUG,
            "DEBUG",
            stylize_log,
            *values,
            sep=sep,
            end=end,
            file=file,
            flush=flush,
        )

    def log_info(
        self,
        *values: object,
        sep: str | None = " ",
        end: str | None = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
    ):
        self._log(
            logging.INFO,
            "INFO",
            stylize_log,
            *values,
            sep=sep,
            end=end,
            file=file,
            flush=flush,
        )

    def log_warning(
        self,
        *values: object,
        sep: str | None = " ",
        end: str | None = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
    ):
        self._log(
            logging.WARNING,
            "WARNING",
            stylize_warning,
            *values,
            sep=sep,
            end=end,
            file=file,
            flush=flush,
        )

    def log_error(
        self,
        *values: object,
        sep: str | None = " ",
        end: str | None = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
    ):
        self._log(
            logging.ERROR,
            "ERROR",
            stylize_error,
            *values,
            sep=sep,
            end=end,
            file=file,
            flush=flush,
        )

    def log_critical(
        self,
        *values: object,
        sep: str | None = " ",
        end: str | None = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
    ):
        self._log(
            logging.CRITICAL,
            "CRITICAL",
            stylize_error,
            *values,
            sep=sep,
            end=end,
            file=file,
            flush=flush,
        )

    def _log(
        self,
        level: int,
        label: str,
        style_fn,
        *values: object,
        sep: str | None = " ",
        end: str | None = "\n",
        file: TextIO | None = sys.stderr,
        flush: bool = True,
    ):
        if self._shared_ctx.get_logging_level() <= level:
            sep = " " if sep is None else sep
            message = sep.join([f"{value}" for value in values])
            stylized_message = style_fn(f"[{label}] {message}")
            self.print(stylized_message, sep=sep, end=end, file=file, flush=flush)

    def _create_line_prefix(self) -> str:
        icon = self._icon
        if self.session is None:
            max_name_length = len(self._task_name) + len(icon)
        else:
            max_name_length = max(
                len(name) + len(icon) for name in self.session.task_names
            )
        styled_task_name = f"{icon} {self._task_name}"
        padded_styled_task_name = styled_task_name.rjust(max_name_length + 1)
        if self._attempt == 0:
            attempt_status = "".ljust(5)
        else:
            attempt_status = f"{self._attempt}/{self._max_attempt}".ljust(5)
        now = datetime.datetime.now()
        formatted_time = now.strftime("%y%m%d %H:%M:%S.%f")[:19] + " "
        return f"{formatted_time}{attempt_status} {padded_styled_task_name} ⬤ "
