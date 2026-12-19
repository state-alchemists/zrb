"""Private upload directory storage and JSON payload validation for web chat routes."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from zrb.util.string.conversion import to_safe_filename

if TYPE_CHECKING:
    from fastapi import Request


def save_uploaded_attachment(session_id: str, filename: str, data: bytes) -> str:
    """Persist an uploaded attachment to a per-session temp dir, return its path.

    Per-session upload directories are removed by `cleanup_session_uploads`
    when the session is removed or cleaned up.
    """
    upload_root = _upload_root()
    _ensure_private_dir(upload_root)
    # `session_id` is untrusted: `..` would chmod the shared temp dir.
    safe_session = to_safe_filename(session_id)
    if not safe_session:
        raise ValueError(f"Invalid session id: {session_id!r}")
    upload_dir = os.path.join(upload_root, safe_session)
    # Assert containment rather than rely on `to_safe_filename`'s behavior.
    if os.path.dirname(os.path.abspath(upload_dir)) != os.path.abspath(upload_root):
        raise ValueError(f"Invalid session id: {session_id!r}")
    _ensure_private_dir(upload_dir)
    # The client filename contributes only its (already sniff-checked) extension.
    extension = os.path.splitext(os.path.basename(filename))[1][:16]
    if not extension.isascii() or any(c in extension for c in '\\/:*?"<>|\0'):
        extension = ""
    entry = f"{uuid.uuid4().hex}{extension}"
    _write_into_dir(upload_dir, entry, data)
    return os.path.join(upload_dir, entry)


def cleanup_session_uploads(session_id: str) -> None:
    """Remove the per-session upload directory under the upload root, if present."""
    safe_session = to_safe_filename(session_id)
    if not safe_session:
        return
    upload_root = os.path.abspath(_upload_root())
    upload_dir = os.path.abspath(os.path.join(upload_root, safe_session))
    if os.path.dirname(upload_dir) != upload_root:
        return
    if not os.path.isdir(upload_dir) or os.path.islink(upload_dir):
        return
    shutil.rmtree(upload_dir, ignore_errors=True)


async def read_json_body(request: "Request") -> dict[str, object]:
    """Parse the request body as a JSON object; an empty or malformed body yields ``{}``."""
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def get_optional_text(body: dict[str, object], key: str) -> str | None:
    """A text field of the JSON body, or None when it is absent or not text."""
    value = body.get(key)
    return value if isinstance(value, str) else None


def is_string_list(value: object) -> TypeGuard[list[str]]:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def get_attachments_problem(attachments: object) -> str | None:
    """Why the client's `attachments` value is refused, or None when it is fine.

    A missing field or `null` means no attachments. Anything else must be a list
    of paths the upload endpoint returned.
    """
    if attachments is None:
        return None
    if not is_string_list(attachments):
        return "Field 'attachments' must be a list of strings"
    if not all(_is_uploaded_attachment(path) for path in attachments):
        return (
            "Field 'attachments' must only hold paths returned by the "
            "attachment upload endpoint"
        )
    return None


def _ensure_private_dir(path: str) -> None:
    """Create *path* 0700, refusing a symlink or a directory another user owns.

    The upload root has a fixed name under the shared temp dir, so another
    local user could pre-create it as a symlink. Mirrors
    `llm/engine/agent/spill.py::_ensure_root`.
    """
    os.makedirs(path, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or os.path.islink(path):
        raise PermissionError(f"Upload dir must be a directory, not a symlink: {path}")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise PermissionError(f"Upload dir must be owned by the current user: {path}")
    os.chmod(path, 0o700)


def _upload_root() -> str:
    """The directory every web chat upload is written under."""
    return os.path.join(tempfile.gettempdir(), "zrb_web_chat_uploads")


def _is_uploaded_attachment(path: str) -> bool:
    """True when *path* resolves, symlinks followed, to a file inside the upload root.

    The web endpoint takes attachment paths from the client, so it may only
    accept files `save_uploaded_attachment` wrote: anything else would let a
    client read any server file the process can see (images and PDFs) without
    a tool approval.
    """
    root = os.path.realpath(_upload_root())
    try:
        resolved = os.path.realpath(path)
    except ValueError:  # an embedded NUL byte
        return False
    return os.path.isfile(resolved) and Path(resolved).is_relative_to(root)


def _write_into_dir(directory: str, entry: str, data: bytes) -> None:
    """Write *data* to *entry* inside *directory*, resolving the name once.

    Writing through a held directory descriptor closes the check-then-open
    race where the directory is swapped for a symlink; `O_EXCL | O_NOFOLLOW`
    refuses a planted entry. Windows lacks `dir_fd`/`O_NOFOLLOW` and falls
    back to `O_EXCL` alone.
    """
    binary = getattr(os, "O_BINARY", 0)
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | binary
        fd = os.open(os.path.join(directory, entry), flags, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return
    dir_fd = os.open(directory, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        info = os.fstat(dir_fd)
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise PermissionError(
                f"Upload dir must be owned by the current user: {directory}"
            )
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | binary
        fd = os.open(entry, flags, 0o600, dir_fd=dir_fd)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    finally:
        os.close(dir_fd)
