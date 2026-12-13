"""The signature of a print function a task may be handed.

It promises no more than `print`'s own keywords, so a caller that emits output
takes this instead of the concrete printer and can be given the context's printer
or anything that spells the same call."""

from typing import Protocol, TextIO


class PrintFn(Protocol):
    def __call__(
        self,
        *values: object,
        sep: str = " ",
        end: str = "\n",
        file: TextIO | None = None,
        flush: bool = False,
    ) -> None:
        pass
