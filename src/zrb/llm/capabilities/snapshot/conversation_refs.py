"""One git ref per conversation, `refs/zrb/<name>-<hash>`, in a rewind store:
its name, its newest commit, and the housekeeping that copies or drops it."""

from __future__ import annotations

import hashlib

from zrb.llm.capabilities.snapshot.store import SnapshotStore
from zrb.util.string.conversion import to_safe_filename

_REF_PREFIX = "refs/zrb/"


def get_snapshot_ref(session: str) -> str:
    """Conversation *session*'s history."""
    return f"{_REF_PREFIX}{create_readable_key(session, session)}"


def create_readable_key(name: str, identity: str) -> str:
    """*name* made filename- and ref-safe, plus a hash of *identity* to avoid collisions."""
    digest = hashlib.sha256(identity.encode("utf-8", "surrogateescape")).hexdigest()
    return f"{to_safe_filename(name)[:40]}-{digest[:16]}"


def read_head(store: SnapshotStore, session: str, deadline: float) -> str | None:
    """The newest snapshot of *session*'s history in *store*, if any."""
    result = store.run_git(
        ["rev-parse", "--verify", "-q", get_snapshot_ref(session)], deadline=deadline
    )
    return result.stdout.strip() if result.returncode == 0 else None


def copy_history_ref(
    store: SnapshotStore, source: str, target: str, deadline: float
) -> None:
    """Point *target*'s history at *source*'s, or drop it when *source* has none."""
    head = read_head(store, source, deadline)
    if head is not None:
        store.git(["update-ref", get_snapshot_ref(target), head], deadline=deadline)
    elif read_head(store, target, deadline) is not None:
        store.git(["update-ref", "-d", get_snapshot_ref(target)], deadline=deadline)


def delete_stale_refs(
    store: SnapshotStore, cutoff: float, keep_session: str, deadline: float
) -> None:
    """Drop the conversations' refs whose newest snapshot is older than
    *cutoff*, never *keep_session*'s."""
    for ref in _find_stale_refs(store, cutoff, deadline):
        if ref != get_snapshot_ref(keep_session):
            store.git(["update-ref", "-d", ref], deadline=deadline)


def _find_stale_refs(store: SnapshotStore, cutoff: float, deadline: float) -> list[str]:
    listing = store.git(
        [
            "for-each-ref",
            "--format=%(committerdate:unix) %(refname)",
            _REF_PREFIX,
        ],
        deadline=deadline,
    )
    stale: list[str] = []
    for line in listing.splitlines():
        stamp, _, ref = line.partition(" ")
        if stamp.isdigit() and int(stamp) < cutoff:
            stale.append(ref)
    return stale
