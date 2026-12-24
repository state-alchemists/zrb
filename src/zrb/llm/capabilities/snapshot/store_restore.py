"""Running a restore against a store: what `restore.py` decides to change,
written to the directory and checked afterwards."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING

from zrb.llm.capabilities.snapshot.command import SnapshotError
from zrb.llm.capabilities.snapshot.git_plumbing import parse_index_entries
from zrb.llm.capabilities.snapshot.restore import (
    RestoreTarget,
    find_clashes,
    find_created_since,
    find_lacking,
    plan_restore,
)
from zrb.llm.capabilities.snapshot.store_index import (
    DirectoryIndexer,
    operation_index,
)
from zrb.llm.capabilities.snapshot.store_snapshot import Snapshot
from zrb.llm.capabilities.snapshot.store_tree import TreeEditor

if TYPE_CHECKING:
    from zrb.llm.capabilities.snapshot.store import SnapshotStore

logger = logging.getLogger(__name__)


class TreeRestorer:
    """Makes the work tree of *store* match a snapshot."""

    def __init__(
        self,
        store: SnapshotStore,
        indexer: DirectoryIndexer,
        trees: TreeEditor,
        ignore_dirs: frozenset[str],
        exclude_paths: list[str],
    ):
        self._store = store
        self._indexer = indexer
        self._trees = trees
        self._ignore_dirs = ignore_dirs
        self._exclude_paths = exclude_paths

    def restore(self, snapshot: Snapshot, deadline: float | None) -> list[str]:
        """Make the directory match *snapshot*; the paths it could not."""
        store = self._store
        with operation_index(store.index, from_cache=True) as index:
            listing, unreadable = self._indexer.index_directory(index, deadline)
            before = self._trees.write_tree(index, deadline)
            current = parse_index_entries(
                store.git(["ls-files", "--stage", "-z"], index=index, deadline=deadline)
            )
            final, in_the_way = self._compose_tree(
                snapshot,
                RestoreTarget(
                    workdir=store.work_tree,
                    paths=self._trees.list_paths(snapshot.tree, deadline),
                    listing=listing,
                    unreadable=unreadable,
                    current=current,
                    ignore_dirs=self._ignore_dirs,
                    exclude_paths=self._exclude_paths,
                    deadline=deadline,
                ),
            )
            meant = self._trees.list_changed_paths(before, final, deadline)
            left_behind = self._write_tree(final, meant, index, deadline)
            return sorted(set(left_behind) | in_the_way)

    def _compose_tree(
        self, snapshot: Snapshot, target: RestoreTarget
    ) -> tuple[str, set[str]]:
        """The tree a restore writes — *snapshot*'s, less what the plan leaves
        alone, plus the files kept — and the paths in its way."""
        deadline = target.deadline
        plan = plan_restore(target)
        wanted_tree = self._trees.edit(
            snapshot.tree,
            remove=sorted(plan.left_alone | plan.in_the_way),
            deadline=deadline,
        )
        wanted = self._trees.list_paths(wanted_tree, deadline)
        lacking = find_lacking(target.workdir, target.current, set(wanted))
        created = set(
            find_created_since(lacking, snapshot, target.listing.repositories)
        )
        kept = [path for path in lacking if path not in created]
        # A kept file where the snapshot has a directory, or under a path
        # it has as a file: the tree cannot hold both, and the file stays.
        clashing = find_clashes(wanted, kept)
        final = self._trees.edit(
            wanted_tree,
            add=[
                f"{target.current[path][0]} {target.current[path][1]}\t{path}"
                for path in kept
            ],
            remove=sorted(clashing),
            deadline=deadline,
        )
        return final, set(plan.in_the_way) | clashing

    def _write_tree(
        self, final: str, meant: list[str], index: str, deadline: float | None
    ) -> list[str]:
        """Write *final* to the directory; the paths of *meant* it left behind."""
        try:
            self._write_tree_to_disk(final, index, deadline)
            return self._find_left_behind(meant, final, index, deadline)
        except (SnapshotError, OSError) as e:
            logger.warning(f"Restore stopped partway: {e}")
            return meant

    def _write_tree_to_disk(
        self, tree: str, index: str, deadline: float | None
    ) -> None:
        """`read-tree -u --reset` *tree* into the directory. A write it cannot
        make is not raised: git makes every other one, and the caller finds
        what is left behind by comparing the directory with *tree*."""
        result = self._store.run_git(
            ["read-tree", "-u", "--reset", tree], index=index, deadline=deadline
        )
        if result.returncode != 0:
            logger.warning(
                f"Restore could not write every file: {result.stderr.strip()}"
            )

    def _find_left_behind(
        self, meant: Iterable[str], final: str, index: str, deadline: float | None
    ) -> list[str]:
        """The paths of *meant*, the ones a restore meant to change, that the
        directory does not hold as *final* has them."""
        meant = set(meant)
        self._indexer.index_directory(index, deadline)
        actual = self._trees.write_tree(index, deadline)
        return [
            path
            for path in self._trees.list_changed_paths(final, actual, deadline)
            if path in meant
        ]
