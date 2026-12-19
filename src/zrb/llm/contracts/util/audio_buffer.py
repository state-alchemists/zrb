"""Audio buffer helpers shared by local and page-backed voice streams.

Keeping `Rechunker`, `AudioCallback`, and `import_numpy` in L0 breaks the
import cycle between `page_transport` and the dictation/speech packages.
"""

from __future__ import annotations

from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy
    from numpy.typing import NDArray

    Samples = NDArray[numpy.float32]

AudioCallback = Callable[["Samples", int, None, None], None]


def import_numpy() -> ModuleType:
    """numpy alone, or a `RuntimeError` saying how to install it.

    The page's microphone is read off the network, so it needs no PortAudio:
    nothing here opens a device to have.
    """
    try:
        # lazy: numpy is a zrb[voice] extra
        import numpy as np
    except (ImportError, OSError) as e:
        raise RuntimeError(
            "The page's microphone needs numpy from the zrb[voice] extra "
            f"({e}): pip install 'zrb[voice]'"
        ) from e
    return np


class Rechunker:
    """Audio of any block length handed on in blocks of exactly *blocksize*."""

    def __init__(
        self, np: ModuleType, blocksize: int, emit: Callable[["Samples"], None]
    ) -> None:
        self._np = np
        self._blocksize = blocksize
        self._emit = emit
        self._pending = np.zeros(0, dtype=np.float32)

    def append(self, samples: "Samples") -> None:
        """Add *samples*; every whole block they complete is emitted."""
        pending = self._np.concatenate((self._pending, samples))
        whole = len(pending) // self._blocksize * self._blocksize
        for start in range(0, whole, self._blocksize):
            self._emit(pending[start : start + self._blocksize])
        self._pending = pending[whole:]
