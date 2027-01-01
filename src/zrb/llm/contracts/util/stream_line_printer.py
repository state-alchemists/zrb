"""Lays a run's streamed lines out at one handler's indentation and prints them."""

from collections.abc import Callable

from zrb.llm.contracts.util.streamed_block import (
    CONTINUATION_PAD,
    EVENT_INDENT,
    PrintKind,
)


class LinePrinter:
    """Formats content at an indentation and hands it to a `print_fn(text, kind)`.

    `prefix` is what the next event's first line starts with. A handler is rebuilt
    on every tool-approval round-trip, so it starts mid-turn and its first line
    needs the separator too.
    """

    def __init__(self, print_fn: Callable[[str, str], object], indent_level: int):
        self._print_fn = print_fn
        self.indentation = EVENT_INDENT * indent_level
        self.continuation = f"{self.indentation}{CONTINUATION_PAD}"
        self.prefix = ""
        self.reset_prefix()

    def reset_prefix(self) -> None:
        self.prefix = f"\n{self.indentation}"

    def format(self, content: str, preserve_leading_newline: bool = False) -> str:
        has_trailing_newline = content.endswith("\n")
        if has_trailing_newline:
            content = content[:-1]
        if preserve_leading_newline:
            body = content[1:] if content.startswith("\n") else content
            wrapped = "\n" + body.replace("\n", f"\n{self.continuation}")
        else:
            wrapped = content.replace("\n", f"\n{self.continuation}")
        return wrapped + "\n" if has_trailing_newline else wrapped

    def write(
        self,
        content: str,
        preserve_leading_newline: bool = False,
        kind: PrintKind = "text",
    ):
        return self._print_fn(self.format(content, preserve_leading_newline), kind)

    def emit(self, text: str, kind: str):
        return self._print_fn(text, kind)
