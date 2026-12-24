"""What a snapshot holds: its tree, and what the tree cannot hold."""

from __future__ import annotations

from typing import NamedTuple


class Snapshot(NamedTuple):
    """A snapshot's tree, and what it knows about the directory that its tree
    cannot hold — which a restore needs to tell a file that did not exist
    then from one the snapshot never saw. Paths are relative to the work
    tree."""

    #: The snapshot's tree SHA.
    tree: str
    #: Files left out because git could not read them.
    unreadable: tuple[str, ...] = ()
    #: Every other path that existed but the tree does not hold, apart from
    #: `DEFAULT_IGNORE_DIRS` and the excluded paths: what each repository
    #: ignored, and the directories that could not be read. A directory ends
    #: in `/`.
    left_out: tuple[str, ...] = ()
    #: The repositories it listed; `""` is the work tree itself.
    repositories: tuple[str, ...] = ()
