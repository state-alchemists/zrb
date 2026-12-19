"""The built-in page transport: the face server `LLM_FACE_SERVER_URL` names.

A page a browser serves carries the microphone, the speaker and the text box,
and zrb reaches all three over the routes
`zrb.llm.contracts.util.face_server` names. This is that page as one
`AnyPageTransport`: nothing is opened here until a caller asks for a stream, so
importing this costs nothing and a session that never touches the voice never
reads the setting.

`is_local` is ``False`` by construction — naming a server is saying the voice is
on the other end of it — which is why the player opens no device of this machine
while this transport is the one in use.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.llm.contracts.util.audio_buffer import import_numpy
from zrb.llm.contracts.util.face_server import get_remote_headers
from zrb.llm.presentation.face_server.remote_microphone import RemoteMicrophone
from zrb.llm.presentation.face_server.remote_output_stream import RemoteOutputStream
from zrb.llm.presentation.face_server.remote_typed import RemoteTyped

if TYPE_CHECKING:
    from zrb.llm.presentation.dictation.any_microphone import AnyMicrophone
    from zrb.llm.presentation.speech.any_output_stream import AnyOutputStream
    from zrb.llm.presentation.typed.any_typed_reader import AnyTypedReader

# How long one socket operation to the page's speaker may take, kept under the
# player's open deadline (`STREAM_OPEN_TIMEOUT_SECONDS`) so a server that does
# not answer is reported by name instead of as a stuck audio device. A LAN, or
# a phone's wifi, has this much room for one write.
SPEAKER_TIMEOUT_SECONDS = 2.0
# How long the page's microphone may send nothing before it is taken for gone.
# The server keeps a silent route alive with one frame of silence about every
# 15 seconds, so twice that is quiet even for a route nothing is speaking into.
MICROPHONE_READ_TIMEOUT_SECONDS = 30.0


class FaceServerTransport:
    """The face server at *url*: its microphone, its speaker and its text box.

    The three routes are read and written as the contract in
    `zrb.llm.contracts.util.face_server` spells them, and the format check stays
    here rather than becoming a setting: a microphone that sends anything but
    16-bit mono at the expected rate is reported instead of heard at the wrong
    speed. A transport of your own reads its own bytes, so it answers that
    question itself.
    """

    is_local = False

    def __init__(self, url: str) -> None:
        self._url = url

    def open_microphone(
        self, sample_rate: int, block_frames: int, callback: Callable[..., None]
    ) -> "AnyMicrophone":
        """The page's microphone at *sample_rate*, in blocks of *block_frames*."""
        return RemoteMicrophone(
            import_numpy(),
            callback,
            url=self._url,
            headers=get_remote_headers(),
            samplerate=sample_rate,
            blocksize=block_frames,
            timeout=MICROPHONE_READ_TIMEOUT_SECONDS,
        )

    def open_speaker(
        self, sample_rate: int, block_frames: int, read: Callable[[int], bytes]
    ) -> "AnyOutputStream":
        """The page's speaker: *read* answers each *block_frames* of samples."""
        return RemoteOutputStream(
            read=read,
            sample_rate=sample_rate,
            block_frames=block_frames,
            url=self._url,
            headers=get_remote_headers(),
            timeout=SPEAKER_TIMEOUT_SECONDS,
        )

    def open_typed(self) -> "AnyTypedReader | None":
        """The page's text box, which a face server always answers with.

        Whether that page has a box at all is the route's answer, not this
        transport's: a server that serves none ends the reader, which is how a
        session without a text box stays quiet. So this never says ``None``.
        """
        return RemoteTyped(self._url, get_remote_headers())
