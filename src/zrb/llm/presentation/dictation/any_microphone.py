"""The microphone zrb dictates from, as far as dictation uses one.

`sounddevice`'s `InputStream` is what opens on this machine, and the page's
microphone stands in for it where the voice is a page's; naming the part of
either that `listen` asks for keeps dictation typed without holding PortAudio's
module in an annotation. Blocks reach the caller through the callback it was
opened with, so a stream is started and closed here rather than read from.
"""

from __future__ import annotations

from typing import Protocol


class AnyMicrophone(Protocol):
    """A microphone: start it, close it, and read `active` of it.

    `active` is PortAudio's name for whether audio is still arriving, and the one
    `listen` reads of either microphone. It is not declared below because a
    microphone's `active` is a property — read-only, as no caller sets it — while
    a declared attribute would admit a write.
    """

    def start(self) -> None: ...

    def close(self) -> None: ...
