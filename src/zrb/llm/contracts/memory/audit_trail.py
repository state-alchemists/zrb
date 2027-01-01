"""The store's git audit trail: one best-effort commit per write."""

import os
import subprocess

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths
from zrb.llm.contracts.memory.paths import (
    ARCHIVE_DIR,
    DAYS_DIR,
    DIARY_DIR,
    FACTS_DIR,
    GITIGNORE_FILE,
    JOURNAL_DIR,
    LEGACY_CORE_FILE,
    LOG_DIR,
    WEEK_DIR,
    WEEKS_DIR,
    YEARS_DIR,
)

# How long a git call may take before the commit is abandoned. A commit is an
# audit trail, never a prerequisite: a store on a slow or full disk must still
# accept a claim.
_GIT_TIMEOUT_SECONDS = 20

# What the audit trail owns. A commit stages *and names* only these, because
# `LLM_MEMORY_DIR` may point at a directory holding something else — a checkout, a
# scratch note, a credential — and a store that commits its neighbour's files is a
# store that leaks them. Naming them at the commit matters as much as staging them:
# the index is shared with whoever else works in the repository, and a bare commit
# takes along everything they had staged.
_MANAGED_PATHS = (
    FACTS_DIR,
    DIARY_DIR,
    WEEK_DIR,
    LOG_DIR,
    os.path.join(JOURNAL_DIR, DAYS_DIR),
    os.path.join(JOURNAL_DIR, WEEKS_DIR),
    os.path.join(JOURNAL_DIR, YEARS_DIR),
    os.path.join(JOURNAL_DIR, ARCHIVE_DIR),
    GITIGNORE_FILE,
)

# Written inside `.git` when *this* store created the repository. A `.git` without
# it belongs to somebody else, and this store must not add its commits to that
# history.
_OWNED_MARKER = os.path.join(".git", "zrb-memory")


def git_commit(message: str) -> None:
    """Commit the store's own files, and only those. Best effort: a failure never
    fails a write."""
    if not CFG.LLM_MEMORY_GIT_ENABLED:
        return
    root = paths.memory_dir()
    if _repository_for(root) is None:
        return
    managed = [
        name for name in _MANAGED_PATHS if os.path.exists(os.path.join(root, name))
    ]
    stage_targets: list[str] = []
    if managed:
        if _git(root, "add", "-A", "--", *managed) is None:
            return
        stage_targets.extend(managed)
    stage_targets.extend(_stage_deleted_legacy_core(root))
    if not stage_targets:
        return
    staged = _staged_paths(root, stage_targets)
    if not staged:
        return
    _commit_staged(root, message, staged)


def git_commit_tracked_deletion(relative_path: str, message: str) -> None:
    """Stage and commit the deletion of a single already-tracked file, best effort.

    Never initializes a new repository and never stages an existing or untracked
    file, so removing a retired file like ``core.md`` keeps the audit repo clean
    without sweeping in anything else.
    """
    if not CFG.LLM_MEMORY_GIT_ENABLED:
        return
    root = paths.memory_dir()
    if _existing_repository_for(root) is None:
        return
    if os.path.exists(os.path.join(root, relative_path)):
        return
    if not _is_tracked(root, relative_path):
        return
    if _git(root, "add", "-u", "--", relative_path) is None:
        return
    staged = _staged_paths(root, [relative_path])
    if staged:
        _commit_staged(root, message, staged)


def _stage_deleted_legacy_core(root: str) -> list[str]:
    if os.path.exists(os.path.join(root, LEGACY_CORE_FILE)):
        return []
    if not _is_tracked(root, LEGACY_CORE_FILE):
        return []
    if _git(root, "add", "-u", "--", LEGACY_CORE_FILE) is None:
        return []
    return [LEGACY_CORE_FILE]


def _is_tracked(root: str, relative_path: str) -> bool:
    return _git(root, "ls-files", "--error-unmatch", "--", relative_path) is not None


def _commit_staged(root: str, message: str, staged: list[str]) -> None:
    _git(
        root,
        "-c",
        "user.name=zrb-memory",
        "-c",
        "user.email=zrb-memory@localhost",
        "commit",
        "-q",
        "-m",
        message,
        "--",
        *staged,
    )


def _staged_paths(root: str, managed: list[str]) -> list[str]:
    """The files this store staged, as names the commit accepts.

    Directories are not paths to git: a `diary` with no entry in it yet matches
    nothing, and one unmatched name makes git refuse the whole commit — so the
    list comes from the index instead. `--relative` keeps each name resolvable
    from the store's directory, which is where the commit runs.
    """
    changed = _git(
        root, "diff", "--cached", "--name-only", "--relative", "--", *managed
    )
    if changed is None:
        return []
    return [line for line in changed.splitlines() if line]


def _existing_repository_for(root: str) -> str | None:
    """An existing repository this store owns, or ``None`` without creating one."""
    if os.path.isdir(os.path.join(root, ".git")):
        marker = os.path.join(root, _OWNED_MARKER)
        return root if os.path.isfile(marker) else None
    if paths.is_store_within_notes():
        enclosing = _enclosing_repository(root)
        if enclosing is not None:
            return enclosing if _is_notes_root(enclosing) else None
    return None


def _repository_for(root: str) -> str | None:
    """The repository this store commits into, or ``None`` if it has none to use.

    Two of them are ours. The store's own: a directory zrb created and marked,
    which is what `LLM_MEMORY_DIR` pointing somewhere else leaves behind. And the
    notes directory, when the store sits inside it and that directory *is* the
    repository — the default layout, where notes and memory share one history.

    A repository that merely contains the notes directory is not ours. A project
    checkout with the notes under it, or a dotfiles repository holding `$HOME`,
    would get memory commits in its history, and its staged work inside them: the
    notes are a guest there, and a guest does not commit.
    """
    existing = _existing_repository_for(root)
    if existing is not None:
        return existing
    if os.path.isdir(os.path.join(root, ".git")):
        return None
    if paths.is_store_within_notes() and _enclosing_repository(root) is not None:
        return None
    return _init_owned_repository(root)


def _is_notes_root(toplevel: str) -> bool:
    """Whether *toplevel* is the notes directory itself, not a directory above it."""
    return os.path.realpath(toplevel) == os.path.realpath(paths.notes_dir())


def _enclosing_repository(root: str) -> str | None:
    """The working tree *root* sits inside, if there is one."""
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None:
        return None
    return top.strip() or None


def _init_owned_repository(root: str) -> str | None:
    """Create this store's own repository and mark it as ours: the root, or None."""
    if _git(root, "init", "-q") is None:
        return None
    try:
        with open(os.path.join(root, _OWNED_MARKER), "w", encoding="utf-8") as f:
            f.write("this repository is the memory store's audit trail\n")
    except OSError:
        return None
    return root


def _git(root: str, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None
