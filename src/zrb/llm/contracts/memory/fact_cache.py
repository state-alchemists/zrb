"""The parsed facts of one directory, re-read only where a file changed.

`store` owns the one instance and hands it the parser, so this module never
reads a document itself.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from typing import NamedTuple

from zrb.llm.contracts.memory import paths
from zrb.llm.contracts.memory.model import Fact, id_error
from zrb.llm.contracts.memory.scope import GLOBAL_SCOPE, normalize_scope
from zrb.util.owner_only import makedirs_owner_only, write_text_owner_only

# What identifies one version of a fact file: a replace gives it a new inode, an
# edit in place a new modification time or size.
_FileStamp = tuple[int, int, int]

FactFileParser = Callable[[str, str], Fact | None]

_META_CACHE_FILENAME = "entries-meta.json"
_META_CACHE_SCHEMA = 2
_meta_cache_write_lock = threading.Lock()


class _CacheEntry(NamedTuple):
    stamp: _FileStamp
    fact: Fact | None
    has_body: bool


class FactCache:
    """The parsed facts of one directory, re-read only where a file changed.

    A turn reads the whole store three or four times (the recall hook twice, the
    memory block once more), and a store of thousands of notes takes most of a
    second to read and parse each time. A `stat` per file is what tells a changed
    note from an unchanged one, so a note written by another session, or edited
    by hand, is read again on the next call and an unchanged one never is.

    Frontmatter metadata is also persisted to the disposable, gitignored
    ``.state/entries-meta.json`` cache so a fresh process can answer subject-only
    reads (`include_bodies=False`) without opening unchanged files.

    Only the last directory is kept: a process reads one store, and a test that
    points at another one replaces it rather than growing beside it.
    """

    def __init__(self) -> None:
        self._directory = ""
        self._version = 0
        self._entries: dict[str, _CacheEntry] = {}
        self._lock = threading.Lock()

    def read(
        self,
        directory: str,
        *,
        parse: FactFileParser,
        include_bodies: bool = True,
    ) -> tuple[int, list[Fact]]:
        """``(version, facts)`` in *directory*, ordered by id, or `OSError`.

        *parse* turns ``(path, file_name)`` into the fact the file holds, or
        ``None`` when the file is not one the store wrote.
        """
        files = _scan_fact_files(directory)
        with self._lock:
            is_same_dir = self._directory == directory
            known = self._entries if is_same_dir else {}
        if not is_same_dir:
            known = _read_meta_cache(directory)
        entries, dirty = _refresh_entries(
            files, known, parse=parse, include_bodies=include_bodies
        )
        with self._lock:
            if self._directory == directory:
                merged = _merge_cache_entries(self._entries, entries)
                changed = dirty or _has_entry_set_changed(self._entries, merged)
            else:
                merged = entries
                changed = True
            if changed:
                self._version += 1
            self._directory, self._entries = directory, merged
            version = self._version
        if dirty or _has_entry_set_changed(known, merged):
            _write_meta_cache(directory, merged)
        facts = [entry.fact for entry in merged.values() if entry.fact is not None]
        facts.sort(key=lambda item: item.id)
        return version, facts


def _scan_fact_files(directory: str) -> list[os.DirEntry[str]]:
    with os.scandir(directory) as scan:
        return [
            entry
            for entry in scan
            if entry.name.endswith(".md") and not entry.name.startswith(".")
        ]


def _refresh_entries(
    files: list[os.DirEntry[str]],
    known: dict[str, _CacheEntry],
    *,
    parse: FactFileParser,
    include_bodies: bool,
) -> tuple[dict[str, _CacheEntry], bool]:
    entries: dict[str, _CacheEntry] = {}
    dirty = False
    for file in files:
        stamp = _stamp(file)
        if stamp is None:
            continue
        cached = known.get(file.name)
        if (
            cached is not None
            and cached.stamp == stamp
            and (not include_bodies or cached.has_body)
        ):
            entries[file.name] = cached
            continue
        # A parse always reads the whole document, body included.
        entries[file.name] = _CacheEntry(stamp, parse(file.path, file.name), True)
        dirty = True
    return entries, dirty


def _stamp(entry: os.DirEntry[str]) -> _FileStamp | None:
    """The file's identity and version, or ``None`` when it vanished meanwhile."""
    try:
        status = entry.stat()
    except OSError:
        return None
    return (status.st_ino, status.st_mtime_ns, status.st_size)


def _merge_cache_entries(
    current: dict[str, _CacheEntry],
    incoming: dict[str, _CacheEntry],
) -> dict[str, _CacheEntry]:
    """Keep already-loaded bodies when a bodyless refresh sees the same stamp."""
    merged: dict[str, _CacheEntry] = {}
    for name, item in incoming.items():
        existing = current.get(name)
        if (
            not item.has_body
            and existing is not None
            and existing.stamp == item.stamp
            and existing.has_body
        ):
            merged[name] = existing
        else:
            merged[name] = item
    return merged


def _has_entry_set_changed(
    known: dict[str, _CacheEntry],
    entries: dict[str, _CacheEntry],
) -> bool:
    return len(entries) != len(known) or set(entries) != set(known)


def _read_meta_cache(facts_directory: str) -> dict[str, _CacheEntry]:
    """Read disposable frontmatter cache, returning empty dict on any error."""
    path = _meta_cache_path(facts_directory)
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict) or payload.get("schema") != _META_CACHE_SCHEMA:
        return {}
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, dict):
        return {}
    loaded: dict[str, _CacheEntry] = {}
    for name, item in raw_entries.items():
        parsed = _decode_meta_entry(item)
        if parsed is not None:
            loaded[str(name)] = parsed
    return loaded


def _write_meta_cache(
    facts_directory: str,
    entries: dict[str, _CacheEntry],
) -> None:
    """Persist frontmatter metadata to `.state/entries-meta.json` (best-effort)."""
    serialized = {
        name: {
            "stamp": list(entry.stamp),
            "fact": None if entry.fact is None else _encode_fact_fields(entry.fact),
        }
        for name, entry in entries.items()
    }
    path = _meta_cache_path(facts_directory)
    payload = json.dumps({"schema": _META_CACHE_SCHEMA, "entries": serialized})
    temporary = os.path.join(
        os.path.dirname(path),
        f".{_META_CACHE_FILENAME}.{os.getpid()}.{threading.get_ident()}.tmp",
    )
    with _meta_cache_write_lock:
        try:
            makedirs_owner_only(os.path.dirname(path))
            write_text_owner_only(temporary, payload)
            os.replace(temporary, path)
        except OSError:
            # Disposable cache: failing to persist never affects correctness.
            _remove_quietly(temporary)


def _meta_cache_path(facts_directory: str) -> str:
    store_root = os.path.dirname(facts_directory)
    return os.path.join(store_root, paths.STATE_DIR, _META_CACHE_FILENAME)


def _remove_quietly(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _decode_meta_entry(item: object) -> _CacheEntry | None:
    if not isinstance(item, dict):
        return None
    stamp = _decode_stamp(item.get("stamp"))
    if stamp is None:
        return None
    fields = item.get("fact")
    if fields is None:
        return _CacheEntry(stamp, None, False)
    fact = _decode_fact_fields(fields)
    return _CacheEntry(stamp, fact, False) if fact is not None else None


def _decode_stamp(raw: object) -> _FileStamp | None:
    if not isinstance(raw, list) or len(raw) != 3:
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in raw):
        return None
    return (raw[0], raw[1], raw[2])


def _encode_fact_fields(fact: Fact) -> dict[str, object]:
    return {
        "id": fact.id,
        "claim": fact.claim,
        "kind": fact.kind,
        "scope": normalize_scope(fact.scope),
        "status": fact.status,
        "pin": fact.pin,
        "tags": list(fact.tags),
        "cues": list(fact.cues),
        "closed_set": fact.closed_set,
        "applies_when": fact.applies_when,
        "when": list(fact.when),
        "until": fact.until,
        "evidence": fact.evidence,
        "source": fact.source,
        "updated": fact.updated,
        "reason": fact.reason,
        "retired_on": fact.retired_on,
        "retired_by": fact.retired_by,
    }


def _decode_fact_fields(fields: object) -> Fact | None:
    if not isinstance(fields, dict):
        return None
    fact_id = fields.get("id")
    claim = fields.get("claim")
    if not isinstance(fact_id, str) or not isinstance(claim, str):
        return None
    fact_id, claim = fact_id.strip(), claim.strip()
    if not fact_id or not claim or id_error(fact_id) is not None:
        return None
    tags = _decode_str_tuple(fields.get("tags", ()))
    cues = _decode_str_tuple(fields.get("cues", ()))
    when = _decode_str_tuple(fields.get("when", ()))
    if tags is None or cues is None or when is None:
        return None
    return Fact(
        id=fact_id,
        claim=claim,
        kind=str(fields.get("kind", "fact")),
        scope=normalize_scope(str(fields.get("scope", GLOBAL_SCOPE))),
        status=str(fields.get("status", "active")),
        pin=bool(fields.get("pin", False)),
        tags=tags,
        cues=cues,
        closed_set=bool(fields.get("closed_set", False)),
        applies_when=str(fields.get("applies_when", "")),
        when=when,
        until=str(fields.get("until", "")),
        evidence=str(fields.get("evidence", "")),
        source=str(fields.get("source", "")),
        updated=str(fields.get("updated", "")),
        reason=str(fields.get("reason", "")),
        retired_on=str(fields.get("retired_on", "")),
        retired_by=str(fields.get("retired_by", "")),
        body="",
    )


def _decode_str_tuple(raw: object) -> tuple[str, ...] | None:
    if not isinstance(raw, (list, tuple)):
        return None
    return tuple(str(item) for item in raw)
