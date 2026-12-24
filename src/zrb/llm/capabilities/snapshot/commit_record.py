"""The commit message of a snapshot: the user's label, the conversation's
message count, and the record of what the commit's tree cannot hold.

A commit's message is

    <label, on one line> [mc:<message count, or ->]

    zrb-snapshot: {"unreadable": [...], "left_out": [...], "repositories": [...]}

The subject is one line and always ends with the count tag, and the record is
read from the body alone, so no label can pass for metadata.
"""

from __future__ import annotations

import json
import re

from zrb.llm.capabilities.snapshot.models import Snapshot
from zrb.llm.capabilities.snapshot.store_snapshot import Snapshot as StoreSnapshot

_RECORD_TAG = "zrb-snapshot: "
_RECORD_FIELDS = ("unreadable", "left_out", "repositories")
_COUNT_TAG = re.compile(r" \[mc:(\d+|-)\]$")


def create_commit_message(
    label: str, message_count: int | None, snapshot: StoreSnapshot
) -> str:
    one_line = " ".join(label.splitlines())
    count = "-" if message_count is None else str(message_count)
    record = {name: list(getattr(snapshot, name)) for name in _RECORD_FIELDS}
    return f"{one_line} [mc:{count}]\n\n{_RECORD_TAG}{json.dumps(record)}"


def parse_commit_subject(subject: str) -> tuple[str, int | None]:
    """A commit subject's label and message count (None when it has none)."""
    match = _COUNT_TAG.search(subject)
    if match is None:
        return subject, None
    count = match.group(1)
    return subject[: match.start()], None if count == "-" else int(count)


def parse_commit_record(tree: str, message: str) -> StoreSnapshot | None:
    """The snapshot of *tree* recorded in a commit body, or None if missing/malformed."""
    _, _, body = message.partition("\n")
    line = next(
        (line for line in body.splitlines() if line.startswith(_RECORD_TAG)), ""
    )
    try:
        record = json.loads(line[len(_RECORD_TAG) :])
    except ValueError:
        return None
    if not isinstance(record, dict):
        return None
    fields: dict[str, tuple[str, ...]] = {}
    for name in _RECORD_FIELDS:
        paths = record.get(name)
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            return None
        fields[name] = tuple(paths)
    return StoreSnapshot(tree.strip(), **fields)


def parse_snapshot_log(log: str) -> list[Snapshot]:
    """The snapshots of `git log --format=%H|%ai|%s` output."""
    snapshots: list[Snapshot] = []
    for line in log.splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3:
            label, message_count = parse_commit_subject(parts[2])
            snapshots.append(
                Snapshot(
                    sha=parts[0],
                    timestamp=parts[1],
                    label=label,
                    message_count=message_count,
                )
            )
    return snapshots
