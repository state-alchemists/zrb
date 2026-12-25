"""The receiving side of session messaging: keep this chat's presence record
fresh and hand what lands in its inbox to the chat (ADR-0091).

One watcher runs per terminal chat. Every `LLM_SESSION_MESSAGE_POLL_INTERVAL`
(capped at `HEARTBEAT_SECONDS`, so a beat is never late) it reads the open
conversation's name, so a `/load` or a rename moves it to the new inbox; it
refreshes the presence record every `HEARTBEAT_SECONDS` and marks it ended when
it stops. Delivery goes through the chat's own queue, the way a background
command's wake-up does: a running turn reads the message at its next model
request, an idle chat takes a turn of its own.

The loop guard is here rather than in the queue: a message over
`LLM_SESSION_MESSAGE_MAX_CONSECUTIVE` is left in the inbox, not dropped, and is
read once the user writes again and the queue's count goes back to zero.

With `LLM_SESSION_MESSAGE_ENABLED` off the loop does not start, and one that is
running when the setting is turned off ends its record and stops, so a chat that
does not use the feature never wakes for it. Turning it back on takes effect at
the next start of the chat.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable

from zrb.config.config import CFG
from zrb.llm.capabilities.session_message.store import (
    HEARTBEAT_SECONDS,
    SessionPresence,
    count_pending,
    drop_forward,
    end_presence,
    take_messages,
    write_presence,
)
from zrb.util.string.name import get_conversation_key

# The least the loop waits, whatever the setting, so a mistyped zero cannot spin
# it.
_MIN_POLL_SECONDS = 0.5


def poll_seconds() -> float:
    """Wait between two polls, from `LLM_SESSION_MESSAGE_POLL_INTERVAL`, read
    per wait so a changed setting applies to the next one. Capped at
    `HEARTBEAT_SECONDS`: the presence record is refreshed by a poll, and one
    left longer than `PRESENCE_TTL_SECONDS` would show a running chat offline."""
    seconds = max(_MIN_POLL_SECONDS, CFG.LLM_SESSION_MESSAGE_POLL_INTERVAL / 1000)
    return min(seconds, HEARTBEAT_SECONDS)


class SessionInboxWatcher:
    """Deliver another session's messages to this chat, and say it is here."""

    def __init__(
        self,
        *,
        get_session_name: Callable[[], str],
        deliver: Callable[[str], None],
        count_unattended: Callable[[], int],
        notify: Callable[[str], None],
    ) -> None:
        self._get_session_name = get_session_name
        self._deliver = deliver
        self._count_unattended = count_unattended
        self._notify = notify
        self._pid = os.getpid()
        self._started_at = time.time()
        self._key = ""
        self._name = ""
        self._last_beat = 0.0
        self._is_holding = False

    async def run(self) -> None:
        """Poll until cancelled or the feature is turned off; the presence
        record is ended on the way out."""
        try:
            while CFG.LLM_SESSION_MESSAGE_ENABLED:
                try:
                    self.poll()
                except OSError as e:
                    # A full disk or a vanished folder costs this poll, not the
                    # chat: the next one tries again.
                    CFG.LOGGER.debug(f"Session inbox poll failed: {e}")
                await asyncio.sleep(poll_seconds())
        finally:
            self.stop()

    def poll(self) -> None:
        """One pass: follow the open conversation, beat, then deliver."""
        if not CFG.LLM_SESSION_MESSAGE_ENABLED:
            self.stop()
            return
        name = self._get_session_name()
        if not name:
            return
        self._follow_conversation(name)
        self._deliver_waiting()

    def stop(self) -> None:
        """Mark this chat's record ended; a later poll opens it again."""
        if self._key:
            try:
                end_presence(self._key, self._pid)
            except OSError as e:
                # Best effort, like a poll: on the way out a full disk must not
                # abort the UI's teardown, and an unended record still goes
                # offline once its heartbeat is stale.
                CFG.LOGGER.debug(f"Could not end the session presence record: {e}")
        self._key = ""
        self._name = ""

    def _follow_conversation(self, name: str) -> None:
        key = get_conversation_key(name)
        if key != self._key:
            self._switch_conversation(key)
        self._beat_if_due(name)

    def _switch_conversation(self, key: str) -> None:
        # `/load` or `/save` opened another conversation: close the old record.
        # The opened one reads its own inbox, so a forward on it no longer applies.
        self.stop()
        self._key = key
        drop_forward(key)

    def _beat_if_due(self, name: str) -> None:
        now = time.time()
        if name == self._name and now - self._last_beat < HEARTBEAT_SECONDS:
            return
        self._name = name
        self._last_beat = now
        write_presence(
            SessionPresence(
                key=self._key,
                name=name,
                cwd=os.getcwd(),
                pid=self._pid,
                started_at=self._started_at,
                seen_at=now,
            )
        )

    def _deliver_waiting(self) -> None:
        limit = CFG.LLM_SESSION_MESSAGE_MAX_CONSECUTIVE
        allowance = limit - self._count_unattended() if limit > 0 else None
        if allowance is not None and allowance <= 0:
            self._hold(limit)
            return
        self._is_holding = False
        for message in take_messages(self._key, allowance):
            self._deliver(message.render())

    def _hold(self, limit: int) -> None:
        """Say once that messages wait, and why; leave them in the inbox."""
        if self._is_holding:
            return
        waiting = count_pending(self._key)
        if waiting == 0:
            return
        self._is_holding = True
        self._notify(
            f"\n[{limit} messages from other sessions in a row with no message "
            f"from you: {waiting} more wait in the inbox until you write.]\n"
        )
