"""What one version of a claim or a day is called, for the delta to compare.

A key pairs the id with the stamp that made it. A fact recorded in the same
second as the block went in is neither "before" nor "after" by a clock, and a
slug alone would freeze out every revision.
"""

from __future__ import annotations

from zrb.llm.contracts.memory.model import Diary, Fact


def claim_key(fact: Fact) -> str:
    """What one version of a claim is called: its id and the stamp that made it."""
    return f"{fact.id}@{fact.updated}"


def diary_key(entry: Diary | None) -> str:
    """The version of a diary entry, in the same shape a claim's key has."""
    return "" if entry is None else f"{entry.id}@{entry.updated}"


def id_of(key: str) -> str:
    """The id inside a `claim_key`. A kebab id never holds `@`, so the last one
    is the separator."""
    return key.rsplit("@", 1)[0]
