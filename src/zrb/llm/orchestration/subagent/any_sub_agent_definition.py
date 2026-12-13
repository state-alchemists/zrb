"""The fields a roster entry must carry to be listed and delegated to.

A name, a description and the path it was read from — nothing here says how an
agent is built from one. `definition.py` is the entry itself.
"""

from __future__ import annotations

from typing import Protocol


class AnySubAgentDefinition(Protocol):
    name: str
    description: str
    path: str
