"""This machine's camera, with a name it does not have looked for on the page.

Termux:API is asked on Android when it is installed and ffmpeg otherwise, and a
name this machine's settled list lacks goes to the page's cameras. How a photo is
actually taken is `termux.py`, `ffmpeg.py` and `remote.py`, one backend each.
"""

from __future__ import annotations

import asyncio

from zrb.llm.contracts.util.deadline import create_deadline, get_remaining
from zrb.llm.presentation.camera.backend.any_camera_backend import AnyCameraBackend
from zrb.llm.presentation.camera.backend.ffmpeg import FfmpegCameraBackend
from zrb.llm.presentation.camera.backend.remote import RemoteCameraBackend
from zrb.llm.presentation.camera.backend.termux import TermuxCameraBackend
from zrb.util.platform import is_termux


class AutoCameraBackend(AnyCameraBackend):
    """This machine's cameras: Termux:API on Android when installed, falling
    back to ffmpeg. Both attempts together take at most *timeout* seconds;
    ``0`` means no limit.

    *remote* is the page's cameras, when there is a page at all. A name this
    machine does not have is looked for there, so `phone-back` reaches the phone
    and `0` still reaches the laptop; a name the page does not answer leaves no
    photo rather than the local camera's, which is the rule the rest of this
    package keeps — a named camera does not become another camera's picture.
    Nothing is asked of a page for a capture that names no device: the default
    is this machine's.

    A name is only called absent once this machine's list has settled: the slow
    platform listings land behind the fast one, so a camera that is about to
    appear must not be handed to the page in the meantime.
    """

    def __init__(
        self,
        termux: TermuxCameraBackend | None = None,
        ffmpeg: FfmpegCameraBackend | None = None,
        timeout: float = 15.0,
        remote: RemoteCameraBackend | None = None,
    ) -> None:
        self._termux = termux or TermuxCameraBackend()
        self._ffmpeg = ffmpeg or FfmpegCameraBackend()
        self._timeout = timeout
        self._remote = remote
        # Who was asked last: this machine, or the page. The hint after a failure
        # belongs to that one, not to whichever backend happens to hold an error.
        self._last_attempt: AnyCameraBackend | None = None

    @property
    def name(self) -> str:
        return "auto"

    async def capture(self, device: str | None) -> bytes | None:
        deadline = create_deadline(self._timeout)
        page = await self._find_remote_for(device, deadline)
        if page is not None:
            self._last_attempt = page
            return await page.capture_by(device, deadline)
        self._last_attempt = self._get_local_backend()
        if is_termux() and self._termux.is_available:
            data = await self._termux.capture_by(device, deadline)
            if data is not None:
                return data
        return await self._ffmpeg.capture_by(device, deadline)

    def list_devices(self) -> list[str]:
        local = self._list_local_devices()
        if self._remote is None:
            return local
        # The page's own, after this machine's: a name both answer to stays the
        # local camera's.
        page = self._remote.list_devices()
        return local + [name for name in page if name not in local]

    def get_failure_hint(self) -> str:
        """What to do about the capture that just failed.

        The hint follows the backend that was asked, not the last one to have an
        error: a page that failed a while ago must not send someone to the face
        server after a camera on this machine did not open.
        """
        asked = self._remote
        if asked is not None and self._last_attempt is asked:
            return asked.get_failure_hint()
        return self._get_local_failure_hint()

    def _get_local_backend(self) -> AnyCameraBackend:
        return self._termux if is_termux() else self._ffmpeg

    def _list_local_devices(self) -> list[str]:
        return self._get_local_backend().list_devices()

    async def _find_remote_for(
        self, device: str | None, deadline: float | None
    ) -> RemoteCameraBackend | None:
        """The page, when *device* is a name this machine does not have.

        Absence is only believed once the list has settled. On Windows the names
        come from a slow ffmpeg probe that lands behind the fast list, so the
        first `list_devices` after a cold cache lacks the very camera about to be
        asked for — and a name that is merely not counted yet must not become the
        page's photo.
        """
        if self._remote is None or not device:
            return None
        if device in self._list_local_devices():
            return None
        # The page's names come from a cache this backend keeps warm, and a name it already
        # claims needs no local probe at all: that is what keeps a slow Windows listing from
        # spending the deadline the page needs to answer.
        if device in self._remote.list_devices():
            return self._remote
        if device in await self._list_settled_local_devices(deadline):
            return None
        return self._remote

    async def _list_settled_local_devices(self, deadline: float | None) -> list[str]:
        """This machine's names once its slow listing has landed; the names it had if that could
        not finish in time.

        It gets at most half of what is left, because the page needs the other half: the name may
        only look absent because the page is the one holding it.
        """
        remaining = get_remaining(deadline)
        budget = None if remaining is None else remaining / 2
        try:
            return await asyncio.wait_for(
                self._get_local_backend().refresh_devices(), timeout=budget
            )
        except (OSError, RuntimeError, ValueError, asyncio.TimeoutError):
            return self._list_local_devices()

    def _get_local_failure_hint(self) -> str:
        if not is_termux():
            return self._ffmpeg.get_failure_hint()
        hint = self._termux.get_failure_hint()
        if self._ffmpeg.last_error:
            hint += f"  ffmpeg said: {self._ffmpeg.last_error}\n"
        return hint
