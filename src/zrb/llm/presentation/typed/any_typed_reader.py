"""The page's text box, as far as a session reads one.

A box is one long stream of messages rather than a call that answers, so what a
caller asks for is a generator: a line is one message, the blank line a server
writes to stay alive is not one, and letting the generator go closes the route.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Protocol


class AnyTypedReader(Protocol):
    """A text box: every line typed on the page, in order, while it is read."""

    def lines(self) -> AsyncGenerator[str, None]: ...
