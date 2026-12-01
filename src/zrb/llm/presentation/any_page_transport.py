"""Where a page's microphone, speaker and text box come from.

A page a browser serves can hold all three, and a chat that hears and speaks
through it needs one object that hands them over: they arrive together, and the
player has to know whether the voice it is about to play is on this machine
before it plays anything — a local device opened beside a page's speaker says
every sentence twice. `is_local` is that answer, and the only part of this
contract a caller reads before it asks for a stream.

The built-in implementation is the face server `LLM_FACE_SERVER_URL` names
(`zrb.llm.presentation.face_server_transport`). One of your own is registered
with `use_page_transport` (`zrb.llm.presentation.page_transport`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.presentation.dictation.any_microphone import AnyMicrophone
    from zrb.llm.presentation.speech.any_output_stream import AnyOutputStream
    from zrb.llm.presentation.typed.any_typed_reader import AnyTypedReader


class AnyPageTransport(Protocol):
    """A page's voice and text box, and whether they are this machine's.

    `is_local` says the audio is this machine's. A transport that says it is not
    is the only place the voice may go, so nothing here may announce a sentence
    a second time or hand one to a player program.

    `open_microphone` takes the rate the caller reads at, the block it reads in,
    and the callback those blocks are handed to; `open_speaker` takes the rate,
    the block a stream asks for samples in, and the `read` that answers it. Both
    come back unstarted, and the caller starts and closes them. `open_typed`
    answers ``None`` where the page has no text box, which is not a fault: a
    text box has no local counterpart to fall back to.
    """

    is_local: bool

    def open_microphone(
        self, sample_rate: int, block_frames: int, callback: Callable[..., None]
    ) -> "AnyMicrophone":
        """The page's microphone, to be started by the caller."""
        ...

    def open_speaker(
        self, sample_rate: int, block_frames: int, read: Callable[[int], bytes]
    ) -> "AnyOutputStream":
        """The page's speaker, to be started by the caller."""
        ...

    def open_typed(self) -> "AnyTypedReader | None":
        """The page's text box, or ``None`` where the page has none."""
        ...
