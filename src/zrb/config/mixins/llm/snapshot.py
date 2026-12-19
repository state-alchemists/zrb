"""LLM working-directory snapshot and `/rewind` settings."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from zrb.config.env_field import EnvField, on_off
from zrb.util.string.conversion import to_boolean


class LLMSnapshotMixin:
    if TYPE_CHECKING:
        ROOT_GROUP_NAME: str  # FoundationMixin

    def __init__(self) -> None:
        self.DEFAULT_LLM_REWIND_ENABLED: str = "on"
        self.DEFAULT_LLM_SNAPSHOT_DIR: str = ""
        self.DEFAULT_LLM_SNAPSHOT_RETENTION: str = "30d"
        self.DEFAULT_LLM_SNAPSHOT_FILE_MAX_MB: str = "50"
        self.DEFAULT_LLM_SNAPSHOT_LOOSE_MAX_FILES: str = "5000"
        self.DEFAULT_LLM_SNAPSHOT_LOOSE_MAX_MB: str = "200"
        self.DEFAULT_LLM_SNAPSHOT_COMMAND_TIMEOUT: str = "30"
        self.DEFAULT_LLM_SNAPSHOT_OPERATION_TIMEOUT: str = "120"
        self.DEFAULT_LLM_SNAPSHOT_LOCK_TIMEOUT: str = "60"
        super().__init__()

    LLM_SNAPSHOT_DIR = EnvField(
        str,
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_SNAPSHOT_DIR
            if cfg.DEFAULT_LLM_SNAPSHOT_DIR
            else os.path.expanduser(
                os.path.join("~", f".{cfg.ROOT_GROUP_NAME}", "llm-snapshots")
            )
        ),
        doc="Directory for LLM conversation snapshots.",
    )

    LLM_SNAPSHOT_RETENTION = EnvField(
        str,
        doc=(
            "How long a conversation's rewind history is kept after its newest "
            "snapshot (e.g. 30d, 2w); older histories are dropped, and their "
            "files pruned from the snapshot store, when a later session starts "
            "in the same directory. 0 keeps every history."
        ),
    )

    LLM_REWIND_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Snapshot the working directory before each turn so /rewind can "
            "restore it: every repository under it by its own .gitignore, and "
            "the files outside any repository up to LLM_SNAPSHOT_LOOSE_MAX_FILES "
            "/ LLM_SNAPSHOT_LOOSE_MAX_MB — past that, rewind is off for the "
            "session and says why. A file larger than LLM_SNAPSHOT_FILE_MAX_MB "
            "is left out, as if ignored: rewind neither restores nor removes it."
        ),
    )

    LLM_SNAPSHOT_FILE_MAX_MB = EnvField(
        float,
        doc=(
            "A file larger than this many MB is left out of every snapshot — "
            "rewind's and the self-review gate's — as if ignored: rewind "
            "neither restores nor removes it, and self-review does not diff it."
        ),
    )

    LLM_SNAPSHOT_LOOSE_MAX_FILES = EnvField(
        int,
        doc=(
            "Most files a snapshot takes outside every git repository, where no "
            "ignore rule bounds it. Past it, rewind is off for the session and "
            "self-review falls back to the file tools' paths."
        ),
    )

    LLM_SNAPSHOT_LOOSE_MAX_MB = EnvField(
        float,
        doc=(
            "Most MB a snapshot takes outside every git repository; past it, the "
            "same as LLM_SNAPSHOT_LOOSE_MAX_FILES."
        ),
    )

    LLM_SNAPSHOT_COMMAND_TIMEOUT = EnvField(
        float,
        doc=(
            "Seconds one git command of a snapshot may take before it is killed. "
            "A rewind snapshot that runs out turns rewind off for the session."
        ),
    )

    LLM_SNAPSHOT_OPERATION_TIMEOUT = EnvField(
        float,
        doc=(
            "Seconds one rewind snapshot or restore may take as a whole, every "
            "git command in it included, once it holds the store; running out "
            "turns rewind off for the session."
        ),
    )

    LLM_SNAPSHOT_LOCK_TIMEOUT = EnvField(
        float,
        doc=(
            "Seconds a rewind snapshot or restore waits for another session's "
            "operation on the same directory before that one operation fails. "
            "Not counted against LLM_SNAPSHOT_OPERATION_TIMEOUT."
        ),
    )
