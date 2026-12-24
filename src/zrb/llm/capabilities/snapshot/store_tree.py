"""Reading and editing git trees in a store, each edit on an index of its own."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from zrb.llm.capabilities.snapshot.git_plumbing import parse_tree_paths
from zrb.llm.capabilities.snapshot.store_index import operation_index

if TYPE_CHECKING:
    from zrb.llm.capabilities.snapshot.store import SnapshotStore


class TreeEditor:
    """Reads trees of *store* and writes new ones derived from them."""

    def __init__(self, store: SnapshotStore):
        self._store = store

    def write_tree(self, index: str, deadline: float | None) -> str:
        """The tree *index* holds, written to the store."""
        return self._store.git(["write-tree"], index=index, deadline=deadline).strip()

    def list_paths(self, treeish: str, deadline: float | None) -> list[str]:
        """Every file path of *treeish*."""
        return parse_tree_paths(
            self._store.git(
                ["ls-tree", "-r", "-z", "--name-only", treeish], deadline=deadline
            )
        )

    def list_changed_paths(
        self, before: str, after: str, deadline: float | None
    ) -> list[str]:
        """The paths that differ between two trees, renames not detected."""
        return split_names(
            self._store.git(
                ["diff", "--name-only", "-z", "--no-renames", before, after],
                deadline=deadline,
            )
        )

    def edit(
        self,
        treeish: str,
        add: Iterable[str] = (),
        remove: Iterable[str] = (),
        deadline: float | None = None,
    ) -> str:
        """*treeish*'s tree with *add* — `update-index --index-info` entries,
        `<mode> <sha>\\t<path>` — put in and *remove*'s paths taken out."""
        added = list(add)
        removed = list(remove)
        git = self._store.git
        with operation_index(self._store.index, from_cache=False) as index:
            git(["read-tree", treeish], index=index, deadline=deadline)
            if added:
                git(
                    ["update-index", "-z", "--index-info"],
                    index=index,
                    stdin="".join(f"{entry}\0" for entry in added),
                    deadline=deadline,
                )
            if removed:
                git(
                    ["update-index", "--force-remove", "-z", "--stdin"],
                    index=index,
                    stdin="".join(f"{path}\0" for path in removed),
                    deadline=deadline,
                )
            return self.write_tree(index, deadline)


def split_names(output: str) -> list[str]:
    """The names in NUL-separated git output."""
    return [name for name in output.split("\0") if name]
