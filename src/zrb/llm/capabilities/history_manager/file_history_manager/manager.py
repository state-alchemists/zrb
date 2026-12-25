"""File-backed conversation history manager with LRU cache, backups, and retention."""

import json
import os
import threading
import warnings
import weakref
from collections import OrderedDict
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ModelMessage

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.capabilities.history_manager.file_history_manager.backup import (
    rotate_conversation_backups,
    write_conversation_backup,
)
from zrb.llm.capabilities.history_manager.file_history_manager.retention import (
    prune_expired_histories,
)
from zrb.llm.capabilities.history_manager.file_history_manager.storage import (
    get_conversation_file_path,
    get_file_mtime,
    get_file_stat,
    is_zrb_owned_history_entry,
    resolve_conversation_read_path,
    write_json_atomically,
)
from zrb.llm.capabilities.history_manager.message_repair import sanitize_history
from zrb.llm.contracts.util.subagent_session_naming import subagent_history_directories
from zrb.llm.contracts.util.synthetic_part import (
    adopt_legacy_provenance,
    stamp_serialized_provenance,
)
from zrb.util.match import fuzzy_match
from zrb.util.owner_only import makedirs_owner_only, tighten_once

# In-RAM cache bound; evicted clean entries reload losslessly from disk.
_MAX_CACHED_CONVERSATIONS = 8

# An empty serialized history is `[]` (2 bytes) or 0 bytes when only reserved;
# larger files contain at least one message.
_EMPTY_HISTORY_MAX_BYTES = 2


class FileHistoryManager(AnyHistoryManager):
    def __init__(self, history_dir: str):
        self._history_dir = os.path.expanduser(history_dir)
        self._lock = threading.RLock()
        self._save_locks: weakref.WeakValueDictionary[str, _ConversationLock] = (
            weakref.WeakValueDictionary()
        )
        # LRU-ordered with most recently used entries at the end.
        self._cache: "OrderedDict[str, list[ModelMessage]]" = OrderedDict()
        # Last synced disk mtime; None means no file existed at sync.
        self._cache_mtime: dict[str, float | None] = {}
        # Unsaved entries stay pinned in cache to prevent data loss.
        self._dirty: set[str] = set()
        self._has_pruned = False
        makedirs_owner_only(self._history_dir)
        tighten_once(self._history_dir, owned_entries=is_zrb_owned_history_entry)

    @property
    def storage_dir(self) -> str:
        """The directory this manager stores conversation files in."""
        return self._history_dir

    def is_dirty(self, conversation_name: str) -> bool:
        """Whether *conversation_name* has in-memory updates not yet persisted."""
        with self._lock:
            return conversation_name in self._dirty

    def cache_sync_mtime(self, conversation_name: str) -> "float | None":
        """The on-disk mtime this conversation's cache entry was last synced
        to, or None if it has never been synced (or had no file at sync
        time)."""
        with self._lock:
            return self._cache_mtime.get(conversation_name)

    def load(self, conversation_name: str) -> "list[ModelMessage]":
        # lazy: heavy third-party
        from pydantic import ValidationError

        file_path, current_mtime = resolve_conversation_read_path(
            self._history_dir, conversation_name
        )

        with self._lock:
            if self._is_cache_fresh(conversation_name, current_mtime):
                self._cache.move_to_end(conversation_name)
                return self._cache[conversation_name]

        if not os.path.exists(file_path):
            return []

        try:
            messages = _read_history_file(file_path)
            if messages is None:
                return []
            return self._cache_loaded(conversation_name, messages, current_mtime)

        except ValidationError as e:
            zrb_print(
                f"Warning: Failed to load history for {conversation_name} even after cleanup: {e}",
                plain=True,
            )
            return []

        except (json.JSONDecodeError, OSError) as e:
            zrb_print(
                f"Warning: Failed to load history for {conversation_name}: {e}",
                plain=True,
            )
            return []

    def update(self, conversation_name: str, messages: "list[ModelMessage]"):
        file_path = get_conversation_file_path(self._history_dir, conversation_name)
        mtime = get_file_mtime(file_path)
        with self._lock:
            self._cache[conversation_name] = messages
            self._cache.move_to_end(conversation_name)
            self._dirty.add(conversation_name)
            self._cache_mtime[conversation_name] = mtime
            self._evict_lru()

    def save(self, conversation_name: str, write_backup: bool = True):
        # lazy: heavy third-party
        from pydantic import ValidationError

        conv_lock = self._get_save_lock(conversation_name)
        with conv_lock.lock:
            with self._lock:
                if conversation_name not in self._cache:
                    return
                messages = self._cache[conversation_name]
            try:
                self._persist(conversation_name, messages, write_backup)
            except ValidationError as e:
                zrb_print(
                    f"Warning: Failed to save history for {conversation_name} due to validation error: {e}",
                    plain=True,
                )
            except OSError as e:
                zrb_print(
                    f"Error: Failed to save history for {conversation_name}: {e}",
                    plain=True,
                )

    def rename(self, conversation_name: str, new_name: str) -> None:
        """Move one conversation's history file to *new_name* (ADR-0045).

        Sub-agent transcripts stay where they are: they hang off the
        conversation's key, which a rename keeps. Timestamped backups stay
        under the old name. For ordinary conversations only (auto-naming
        renames nothing else), so the legacy delegated-transcript path never
        applies.

        Raises `OSError`, leaving everything in place, when the unsaved
        history cannot be written, there is no saved history to move,
        *new_name* exists on disk or is open in memory, or the filesystem
        cannot hard-link. The target is created exclusively (`os.link`), so it
        is never overwritten, even by a concurrent writer."""
        conv_lock = self._get_save_lock(conversation_name)
        with conv_lock.lock:
            self.save(conversation_name, write_backup=False)
            self._ensure_renamable(conversation_name, new_name)
            source = get_conversation_file_path(self._history_dir, conversation_name)
            target = get_conversation_file_path(self._history_dir, new_name)
            if not os.path.exists(source):
                raise OSError(
                    f"Cannot rename '{conversation_name}': it has no saved history "
                    "to move, so it keeps its current name."
                )
            _move_file_exclusively(conversation_name, new_name, source, target)
            with self._lock:
                self._cache.pop(conversation_name, None)
                self._cache_mtime.pop(conversation_name, None)
                self._dirty.discard(conversation_name)

    def search(
        self,
        keyword: str,
        include_delegated: bool = True,
        include_empty: bool = True,
    ) -> list[str]:
        """Conversation names matching *keyword*, newest first among equals.

        `include_delegated=False` omits sub-agent transcripts.
        `include_empty=False` omits conversations that hold no messages — a
        name reserved and then never used leaves a file behind for every such
        attempt, so they otherwise crowd out the ones with something to load.
        """
        if not os.path.exists(self._history_dir):
            return []

        directories = (
            subagent_history_directories(self._history_dir)
            if include_delegated
            else [self._history_dir]
        )
        matches: list[tuple[str, float, float]] = []
        for directory in directories:
            matches.extend(self._search_directory(directory, keyword, include_empty))

        # Lower fuzzy score wins; ties break by newest mtime first.
        matches.sort(key=lambda item: (item[1], -item[2]))
        return [item[0] for item in matches]

    def _cache_loaded(
        self,
        conversation_name: str,
        messages: "list[ModelMessage]",
        current_mtime: float | None,
    ) -> "list[ModelMessage]":
        with self._lock:
            # A concurrent update() may have populated a newer in-memory copy.
            if self._is_cache_fresh(conversation_name, current_mtime):
                self._cache.move_to_end(conversation_name)
                return self._cache[conversation_name]
            self._cache[conversation_name] = messages
            self._cache.move_to_end(conversation_name)
            self._cache_mtime[conversation_name] = current_mtime
            self._evict_lru()
            return messages

    def _ensure_renamable(self, conversation_name: str, new_name: str) -> None:
        with self._lock:
            if conversation_name in self._dirty:
                raise OSError(
                    f"Cannot rename '{conversation_name}': its unsaved history "
                    "could not be written, so it stays under its current name."
                )
            if new_name in self._cache or new_name in self._dirty:
                raise OSError(
                    f"Cannot rename '{conversation_name}' to '{new_name}': that "
                    "conversation is already open in memory and would be overwritten."
                )

    def _persist(
        self,
        conversation_name: str,
        messages: "list[ModelMessage]",
        write_backup: bool,
    ) -> None:
        file_path = get_conversation_file_path(self._history_dir, conversation_name)
        filtered_data = _dump_sanitized(messages)
        if write_json_atomically(file_path, filtered_data) is None:
            # Keep dirty and sync mtime untouched so a failed write is never evicted.
            return
        self._mark_saved(conversation_name, messages, get_file_mtime(file_path))
        self._write_backup_if_enabled(conversation_name, filtered_data, write_backup)

    def _mark_saved(
        self,
        conversation_name: str,
        messages: "list[ModelMessage]",
        new_mtime: float | None,
    ) -> None:
        should_prune = False
        dirty_snapshot: frozenset[str] = frozenset()
        with self._lock:
            # Only clear dirty if no concurrent update() replaced messages.
            if self._cache.get(conversation_name) is messages:
                self._cache_mtime[conversation_name] = new_mtime
                self._dirty.discard(conversation_name)
            if not self._has_pruned:
                self._has_pruned = True
                should_prune = True
                dirty_snapshot = frozenset(self._dirty)
        if should_prune:
            prune_expired_histories(
                self._history_dir, conversation_name, dirty_snapshot
            )

    def _get_save_lock(self, conversation_name: str) -> "_ConversationLock":
        """Return a per-conversation lock, weakly retained while any caller holds it."""
        with self._lock:
            conv_lock = self._save_locks.get(conversation_name)
            if conv_lock is None:
                conv_lock = _ConversationLock()
                self._save_locks[conversation_name] = conv_lock
            return conv_lock

    def _is_cache_fresh(
        self, conversation_name: str, current_mtime: float | None
    ) -> bool:
        """Whether the cached entry is dirty or still matches disk *current_mtime*."""
        return conversation_name in self._cache and (
            conversation_name in self._dirty
            or self._cache_mtime.get(conversation_name) == current_mtime
        )

    def _evict_lru(self) -> None:
        """Drop clean least-recently-used entries beyond the cache bound."""
        while len(self._cache) > _MAX_CACHED_CONVERSATIONS:
            victim = next((key for key in self._cache if key not in self._dirty), None)
            if victim is None:
                return
            self._cache.pop(victim, None)
            self._cache_mtime.pop(victim, None)

    def _write_backup_if_enabled(
        self, conversation_name: str, filtered_data: object, write_backup: bool
    ) -> None:
        """Write and rotate timestamped backups when enabled by caller and config."""
        backup_retain = CFG.LLM_HISTORY_BACKUP_RETAIN
        if not write_backup or backup_retain == 0:
            return
        timestamp = datetime.now()
        written = write_conversation_backup(
            self._history_dir, conversation_name, timestamp, filtered_data
        )
        if written is not None and backup_retain > 0:
            rotate_conversation_backups(
                self._history_dir, conversation_name, keep=backup_retain
            )

    def _search_directory(
        self, directory: str, keyword: str, include_empty: bool
    ) -> list[tuple[str, float, float]]:
        """Collect ``(name, score, mtime)`` matches for ``.json`` files in *directory*."""
        try:
            filenames = os.listdir(directory)
        except OSError:
            return []
        found: list[tuple[str, float, float]] = []
        for filename in filenames:
            if not filename.endswith(".json"):
                continue
            conversation_name = filename[:-5]
            is_match, score = fuzzy_match(conversation_name, keyword)
            if not is_match:
                continue
            file_stat = get_file_stat(os.path.join(directory, filename))
            if (
                not include_empty
                and file_stat is not None
                and file_stat[1] <= _EMPTY_HISTORY_MAX_BYTES
            ):
                continue
            mtime = file_stat[0] if file_stat is not None else 0.0
            found.append((conversation_name, score, mtime))
        return found


class _ConversationLock:
    """Weak-referenceable holder for a per-conversation reentrant save lock."""

    __slots__ = ("lock", "__weakref__")

    def __init__(self) -> None:
        self.lock = threading.RLock()


def _dump_sanitized(messages: "list[ModelMessage]") -> list:
    """Serialize *messages* to JSON data, sanitized and checked to load back."""
    # lazy: heavy third-party
    from zrb.llm.contracts.types import ModelMessagesTypeAdapter

    # pydantic-ai's type adapter union omits BinaryContent, so dumping one
    # warns even though serialization succeeds.
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", message="Pydantic serializer warnings", category=UserWarning
        )
        raw = ModelMessagesTypeAdapter.dump_python(messages, mode="json")
    filtered_data = stamp_serialized_provenance(sanitize_history(raw))
    ModelMessagesTypeAdapter.validate_python(filtered_data)
    return filtered_data


def _move_file_exclusively(
    conversation_name: str, new_name: str, source: str, target: str
) -> None:
    """Hard-link *source* to *target* (never overwriting), then drop *source*."""
    try:
        os.link(source, target)
    except FileExistsError as e:
        raise OSError(
            f"Cannot rename '{conversation_name}' to '{new_name}': "
            f"{target} already exists and would be overwritten."
        ) from e
    try:
        os.unlink(source)
    except OSError as e:
        try:
            os.unlink(target)
        except OSError:
            raise OSError(
                f"Renaming '{conversation_name}' left both {source} and "
                f"{target} in place; remove the one you do not want."
            ) from e
        raise


def _read_history_file(file_path: str) -> "list[ModelMessage] | None":
    """The messages in *file_path*, or None when the file holds only whitespace."""
    # lazy: heavy third-party
    from zrb.llm.contracts.types import ModelMessagesTypeAdapter

    with open(file_path, "r", encoding="utf-8") as stream:
        content = stream.read()
    if not content.strip():
        return None
    data = sanitize_history(json.loads(content))
    return adopt_legacy_provenance(ModelMessagesTypeAdapter.validate_python(data))
