"""Cross-session audio playback lock coordination and `play` entry point."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack

from zrb.config.config import CFG
from zrb.llm.presentation.speech.backend.utterance import Utterance
from zrb.llm.presentation.speech.config import SpeechConfig
from zrb.util.file_lock import FileLockTimeout, hold_file_lock
from zrb.util.owner_only import makedirs_owner_only

logger = logging.getLogger("zrb.llm.presentation.speech.player")

_state_lock = threading.Lock()
_playing_count = 0
_lock_files: dict[str, int] = {}
_WAIT_POLL_SECONDS = 0.25


def is_speaking(lock_file: str | None = None) -> bool:
    """Whether this process or a session sharing a lock file is speaking."""
    with _state_lock:
        if _playing_count:
            return True
        lock_files = {*_lock_files, CFG.LLM_SPEECH_LOCK_FILE}
    if lock_file:
        lock_files.add(lock_file)
    return any(_is_locked(path) for path in lock_files)


def register_lock_file(lock_file: str) -> None:
    """Track *lock_file* as held by an active `Speaker`."""
    with _state_lock:
        _lock_files[lock_file] = _lock_files.get(lock_file, 0) + 1


def unregister_lock_file(lock_file: str) -> None:
    """Release one active `Speaker` reference on *lock_file*."""
    with _state_lock:
        if _lock_files.get(lock_file, 0) <= 1:
            _lock_files.pop(lock_file, None)
        else:
            _lock_files[lock_file] -= 1


def play(
    utterance: Utterance,
    config: SpeechConfig,
    is_still_wanted: "Callable[[], bool] | None" = None,
) -> None:
    """Play *utterance* while holding the resolved audio lock.

    Raises `FileLockTimeout` when another session holds the lock past
    *config.lock_timeout*, and whatever the utterance's player raises.

    With *is_still_wanted*, the wait is a turn rather than a deadline: the lock
    is tried in slices, for as long as another session takes, and given up the
    moment *is_still_wanted* turns false. Looking at the lock and taking it are
    then one act. A look that says "free" is not a promise — a third session can
    take the device before the lock is reached — so waiting on the look alone
    loses a queued sentence. Only the taking is caught: a `FileLockTimeout` out
    of the sentence's own player is the player's failure, not another session,
    and is raised as it is.
    """
    lock_file = config.lock_file or CFG.LLM_SPEECH_LOCK_FILE
    lock_dir = os.path.dirname(lock_file)
    if lock_dir and not os.path.isdir(lock_dir):
        makedirs_owner_only(lock_dir)
    if is_still_wanted is None:
        with hold_file_lock(lock_file, timeout=config.lock_timeout):
            _speak_under_the_lock(utterance, config)
        return
    announced = False
    while True:
        if not is_still_wanted():
            # An interrupt, a newer turn, a narration line whose call has ended:
            # this sentence belongs to a moment that has passed.
            return
        with ExitStack() as device:
            try:
                device.enter_context(hold_file_lock(lock_file, timeout=0))
            except FileLockTimeout:
                # Another session has the device: wait for the next turn.
                pass
            else:
                if not is_still_wanted():
                    # The device is held, and the sentence stopped being wanted
                    # while the lock was taken: an interrupt, a newer turn, a
                    # narration whose call has ended. Checking only before the
                    # take leaves exactly that window, and a sentence spoken into
                    # it is one the caller asked to drop. This second look is
                    # inside the lock, where no other session can take the device,
                    # so it costs nothing and re-opens no gap.
                    return
                _speak_under_the_lock(utterance, config)
                return
        if not announced:
            logger.warning(
                "Speech waits: another session is speaking, so this sentence "
                "is read when that one finishes"
            )
            announced = True
        time.sleep(_WAIT_POLL_SECONDS)


def _is_locked(lock_file: str) -> bool:
    try:
        with hold_file_lock(lock_file, timeout=0):
            return False
    except FileLockTimeout:
        return True
    except OSError:
        return False


def _speak_under_the_lock(utterance: Utterance, config: SpeechConfig) -> None:
    _set_playing(+1)
    try:
        utterance.play(config.player_timeout or None)
    finally:
        _set_playing(-1)


def _set_playing(change: int) -> None:
    global _playing_count
    with _state_lock:
        _playing_count += change
