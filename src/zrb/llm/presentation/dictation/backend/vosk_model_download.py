"""Fetching a vosk model: a bounded download, a checked archive, one atomic rename.

The model zip comes from a URL the user configures, so `VoskDownloadLimits`
bounds what it may cost. `vosk.py` owns the backend that asks for the model.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, BinaryIO

from zrb.config.config import CFG
from zrb.util.async_thread import run_in_daemon
from zrb.util.file import delete_file_quietly

if TYPE_CHECKING:
    import zipfile

logger = logging.getLogger(__name__)

MEGABYTE = 1 << 20

#: How long the model server may take to answer the connection, whatever the
#: configured download timeout says. ``0`` there means the transfer is not
#: capped, which must not also mean a socket that can wait forever: a thread
#: blocked on one cannot be freed, and would outlive the session that asked.
_CONNECT_TIMEOUT_SECONDS = 30.0
_READ_CHUNK_BYTES = 1 << 16


class VoskDownloadLimits:
    """How much a model download may cost, in megabytes.

    A model zip comes from a URL the user configures, so it is untrusted
    input: a hostile or mistyped one can claim any size, and an archive that
    looks small can expand without bound. Every limit is ``0`` for no limit; one
    left ``None`` is read from its `CFG.LLM_DICTATION_VOSK_MAX_*` setting.
    """

    def __init__(
        self,
        max_download_mb: float | None = None,
        max_uncompressed_mb: float | None = None,
        max_file_mb: float | None = None,
        max_files: float | None = None,
    ) -> None:
        if max_download_mb is None:
            max_download_mb = CFG.LLM_DICTATION_VOSK_MAX_DOWNLOAD_MB
        if max_uncompressed_mb is None:
            max_uncompressed_mb = CFG.LLM_DICTATION_VOSK_MAX_UNCOMPRESSED_MB
        if max_file_mb is None:
            max_file_mb = CFG.LLM_DICTATION_VOSK_MAX_FILE_MB
        if max_files is None:
            max_files = CFG.LLM_DICTATION_VOSK_MAX_FILES
        self.max_download = int(max_download_mb * MEGABYTE)
        self.max_uncompressed = int(max_uncompressed_mb * MEGABYTE)
        self.max_file = int(max_file_mb * MEGABYTE)
        self.max_files = int(max_files)


def get_vosk_cache_dir() -> str:
    """Where vosk models are kept: ``~/.cache/vosk``."""
    return os.path.join(os.path.expanduser("~"), ".cache", "vosk")


async def download_vosk_model(
    model_name: str,
    model_url: str,
    timeout: float | None = 120.0,
    limits: "VoskDownloadLimits | None" = None,
) -> str:
    """Download and extract a Vosk model, waiting at most *timeout* seconds
    (``0`` or ``None``: uncapped) for the server to answer.

    The response is streamed in 64 KiB chunks and limited by
    ``limits.max_download``. Extraction validates *limits* before writing to a
    private staging directory, then atomically renames the model into place;
    cancellation closes the socket and worker-owned archive cleanup handles
    files still open during extraction. The connection still has a
    ``_CONNECT_TIMEOUT_SECONDS`` bound when *timeout* is uncapped.

    Returns the model path on success.
    Raises RuntimeError if the download or extraction fails.
    """
    limits = limits or VoskDownloadLimits()
    url = f"{model_url}/{model_name}.zip"
    cache = get_vosk_cache_dir()
    os.makedirs(cache, exist_ok=True)
    target_dir = os.path.join(cache, model_name)
    fail = partial(_build_download_error, model_name, model_url, cache, url)

    logger.info("Downloading Vosk model (%s) from %s", model_name, url)
    response = await _open_response(url, timeout, fail)
    zip_path = await _save_archive(response, cache, model_name, limits, fail)
    try:
        await run_in_daemon(
            _extract_model,
            zip_path,
            cache,
            model_name,
            limits,
            name="zrb-vosk-model-extractor",
        )
    finally:
        delete_file_quietly(zip_path)

    if not os.path.isdir(target_dir):
        raise RuntimeError(
            f"Downloaded model zip did not produce expected directory {target_dir}.\n"
            f"Manually download {model_name}.zip from {model_url}/\n"
            f"and extract to {cache}/"
        )

    logger.info("Vosk model downloaded to %s", target_dir)
    return target_dir


async def _open_response(
    url: str, timeout: float | None, fail: Callable[[Exception], RuntimeError]
) -> BinaryIO:
    # lazy: heavy (stdlib) — urllib.request drags in ssl/http, for a one-shot
    # download path.
    import urllib.request as _urllib

    try:
        return await run_in_daemon(
            lambda: _urllib.urlopen(url, timeout=timeout or _CONNECT_TIMEOUT_SECONDS),
            name="zrb-vosk-download",
            on_orphan=_close_response_quietly,
        )
    except Exception as exc:
        raise fail(exc) from exc


async def _save_archive(
    response: BinaryIO,
    cache: str,
    model_name: str,
    limits: VoskDownloadLimits,
    fail: Callable[[Exception], RuntimeError],
) -> str:
    """The path of the downloaded zip in *cache*; removed again if the download
    fails."""
    try:
        download, zip_path = tempfile.mkstemp(
            prefix=f".{model_name}-", suffix=".zip", dir=cache
        )
    except OSError:
        response.close()
        raise
    try:
        await _stream_response_to_file(response, download, model_name, limits, fail)
    except BaseException:
        delete_file_quietly(zip_path)
        raise
    return zip_path


async def _stream_response_to_file(
    response: BinaryIO,
    download_fd: int,
    model_name: str,
    limits: VoskDownloadLimits,
    fail: Callable[[Exception], RuntimeError],
) -> None:
    try:
        await _copy_within_limit(response, download_fd, model_name, limits)
    except _TooLargeError:
        raise
    except Exception as exc:
        raise fail(exc) from exc
    finally:
        response.close()


async def _copy_within_limit(
    response: BinaryIO, download_fd: int, model_name: str, limits: VoskDownloadLimits
) -> None:
    downloaded = 0
    with os.fdopen(download_fd, "wb") as sink:
        while True:
            chunk = await run_in_daemon(
                response.read, _READ_CHUNK_BYTES, name="zrb-vosk-download-read"
            )
            if not chunk:
                break
            downloaded += len(chunk)
            if limits.max_download and downloaded > limits.max_download:
                raise _TooLargeError(
                    f"{model_name}.zip is larger than the "
                    f"{_bytes_to_mb(limits.max_download)} MB limit "
                    f"({CFG.ENV_PREFIX}_LLM_DICTATION_VOSK_MAX_DOWNLOAD_MB); "
                    f"it had already sent {_bytes_to_mb(downloaded)} MB."
                )
            sink.write(chunk)


def _build_download_error(
    model_name: str, model_url: str, cache: str, url: str, exc: Exception
) -> RuntimeError:
    return RuntimeError(
        f"Failed to download Vosk model from {url}: {exc}\n"
        f"Manually download {model_name}.zip from {model_url}/\n"
        f"and extract to {cache}/"
    )


def _extract_model(
    zip_path: str, cache: str, model_name: str, limits: VoskDownloadLimits
) -> None:
    # lazy: heavy (stdlib) — zipfile drags in lzma/bz2, for a one-shot path.
    import zipfile

    target_dir = os.path.join(cache, model_name)
    staging = tempfile.mkdtemp(prefix=f".{model_name}-", dir=cache)
    try:
        real_staging = os.path.realpath(staging)
        with zipfile.ZipFile(zip_path) as zf:
            _check_archive(zf.infolist(), staging, real_staging, limits)
            zf.extractall(staging)
        staged_model = os.path.join(staging, model_name)
        if os.path.isdir(staged_model) and not os.path.isdir(target_dir):
            try:
                os.rename(staged_model, target_dir)
            except OSError:
                # Another session renamed its copy into place first.
                pass
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        # Removing the archive is this worker's to do, rather than something the
        # caller does once it stops waiting. A cancelled download returns while
        # this is still reading the zip, and an open file cannot be deleted on
        # every platform: the caller's removal is the one that fails there, and
        # nothing else would ever come back for the file.
        delete_file_quietly(zip_path)


def _check_archive(
    members: "list[zipfile.ZipInfo]",
    staging: str,
    real_staging: str,
    limits: VoskDownloadLimits,
) -> None:
    """Reject an archive that escapes *staging* or costs too much, before
    anything is written.

    The sizes come from the archive's own directory, which is as untrusted as
    the rest of it — that is the point. What makes the check sufficient is that
    `zipfile` reads no more than the declared size of a member and verifies its
    CRC, so a member cannot write more than it declared.
    """
    if limits.max_files and len(members) > limits.max_files:
        raise _TooLargeError(
            f"Vosk model archive has {len(members)} files, over the "
            f"{limits.max_files} limit "
            f"({CFG.ENV_PREFIX}_LLM_DICTATION_VOSK_MAX_FILES)."
        )
    total = 0
    for member in members:
        member_path = os.path.realpath(os.path.join(staging, member.filename))
        if member_path != real_staging and not member_path.startswith(
            real_staging + os.sep
        ):
            raise RuntimeError(
                f"Refusing to extract Vosk model: unsafe path in "
                f"archive member {member.filename!r}"
            )
        total += member.file_size
        if limits.max_file and member.file_size > limits.max_file:
            raise _TooLargeError(
                f"Vosk model archive member {member.filename!r} unpacks to "
                f"{_bytes_to_mb(member.file_size)} MB, over the "
                f"{_bytes_to_mb(limits.max_file)} MB per-file limit "
                f"({CFG.ENV_PREFIX}_LLM_DICTATION_VOSK_MAX_FILE_MB)."
            )
    if limits.max_uncompressed and total > limits.max_uncompressed:
        raise _TooLargeError(
            f"Vosk model archive unpacks to {_bytes_to_mb(total)} MB, over the "
            f"{_bytes_to_mb(limits.max_uncompressed)} MB limit "
            f"({CFG.ENV_PREFIX}_LLM_DICTATION_VOSK_MAX_UNCOMPRESSED_MB)."
        )


class _TooLargeError(RuntimeError):
    """A download or archive exceeded one of `VoskDownloadLimits`."""


def _bytes_to_mb(size: int) -> str:
    # `:g`, so a sub-megabyte overage does not read as "0 MB".
    return f"{size / MEGABYTE:g}"


def _close_response_quietly(response: BinaryIO) -> None:
    """Close a response left by a cancelled ``urlopen`` worker.

    Suppress errors because the download already failed with cancellation.
    """
    try:
        response.close()
    except OSError:
        pass
