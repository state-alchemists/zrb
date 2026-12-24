"""The folder layout and file primitives under the session message store.

Paths, atomic JSON writes and quiet reads: nothing here knows what a presence
record or a message is. The meaning lives in `store.py`.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile

from zrb.util.owner_only import makedirs_owner_only
from zrb.util.string.name import get_conversation_key, safe_segment

MESSAGE_SUFFIX = ".json"
CLAIMED_SUFFIX = ".claimed"

_PRESENCE_DIR = "presence"
_INBOX_DIR = "inbox"
_FORWARD_DIR = "forward"


def get_presence_root(directory: str) -> str:
    return os.path.join(directory, _PRESENCE_DIR)


def get_presence_folder(directory: str, key: str) -> str:
    return os.path.join(get_presence_root(directory), _key_segment(key))


def get_presence_path(directory: str, key: str, pid: int) -> str:
    return os.path.join(get_presence_folder(directory, key), f"{pid}{MESSAGE_SUFFIX}")


def get_inbox_path(directory: str, name: str) -> str:
    return os.path.join(directory, _INBOX_DIR, _key_segment(get_conversation_key(name)))


def get_forward_root(directory: str) -> str:
    return os.path.join(directory, _FORWARD_DIR)


def get_forward_path(directory: str, key: str) -> str:
    return os.path.join(
        get_forward_root(directory), f"{_key_segment(key)}{MESSAGE_SUFFIX}"
    )


def list_files(directory: str, suffix: str) -> list[str]:
    """Published files in *directory*, sorted by name; temporaries and claimed
    files are skipped by their leading dot and suffix."""
    try:
        with os.scandir(directory) as entries:
            names = sorted(
                entry.name
                for entry in entries
                if entry.name.endswith(suffix)
                and not entry.name.startswith(".")
                and entry.is_file(follow_symlinks=False)
            )
    except OSError:
        return []
    return [os.path.join(directory, name) for name in names]


def list_folders(directory: str) -> list[str]:
    try:
        with os.scandir(directory) as entries:
            return sorted(
                entry.path for entry in entries if entry.is_dir(follow_symlinks=False)
            )
    except OSError:
        return []


def read_json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json_atomically(path: str, data: object) -> None:
    """Write *data* to a temporary file beside *path*, then move it into place.

    The temporary name starts with a dot, which `list_files` skips, so a reader
    scanning the folder mid-write sees nothing rather than half a message.
    """
    directory = os.path.dirname(path)
    makedirs_owner_only(directory)
    descriptor, tmp_path = tempfile.mkstemp(
        dir=directory, prefix=".zrb-session-", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
        os.replace(tmp_path, path)
    except BaseException:
        remove_quietly(tmp_path)
        raise


def remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _key_segment(key: str) -> str:
    """A file name only *key* maps to: a readable prefix plus a digest.

    `safe_segment` alone drops the characters a path cannot hold, so `a/b` and
    `ab` would share an inbox; the digest of the raw key keeps them apart."""
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return f"{safe_segment(key)[:48]}-{digest}"
