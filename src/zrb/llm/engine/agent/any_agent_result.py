"""What a finished agent run hands back: its output, and the messages it added.

Only those two are named, so a caller that records history or reads an answer
does not depend on the rest of pydantic-ai's result object.
"""

from __future__ import annotations

from typing import Protocol


class AnyAgentResult(Protocol):
    output: object

    def new_messages(self) -> list[object]: ...
