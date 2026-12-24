"""The notice the model gets, the turn after a reply gave the ear no line."""

from __future__ import annotations

import logging

from zrb.llm.presentation.speech.text import needs_spoken_block

logger = logging.getLogger(__name__)

# States the omission and the rule, and nothing about what was heard: a reply
# can be repaired, cut by a barge-in or muted between being written and being
# listened to, and a notice that names a delivery would be wrong in some of those.
_MISSED_LINE_NOTICE = (
    "Your last reply did not end with a line for the ear. While speech is on, "
    "the answer is the `final_result` call: write the line they hear in "
    "`spoken`, and keep the detail in `body`."
)
# Names the call and its two parameters: a model told only about a missing
# `spoken` writes one into the same text again.
_UNSENT_RESULT_NOTICE = (
    "Your last reply answered in text where this turn asked for the "
    "`final_result` call. Call the tool: `spoken` is the line they hear, and "
    "`body` is the detail."
)


class ReplyNotice:
    """What the last reply earned: the *text* to tell the model, empty when the
    reply left the ear a line.

    *is_line_missing* is kept apart from the text because speaking for a missed
    line has its own switch: one is a line in the next request, the other is
    what this turn is heard as. *is_enabled* off keeps the text empty, so
    turning it off is not a promise about the next turn.
    """

    def __init__(self, is_enabled: bool) -> None:
        self._is_enabled = is_enabled
        self.text = ""
        self.is_line_missing = False

    def clear(self) -> None:
        self.text = ""

    def reset(self) -> None:
        self.text = ""
        self.is_line_missing = False

    def note_reply(self, reply: str) -> None:
        """Record whether *reply* left anything for the ear, and log it."""
        self.is_line_missing = needs_spoken_block(reply)
        self.text = ""
        if not self._is_enabled or not self.is_line_missing:
            return
        self.text = _MISSED_LINE_NOTICE
        logger.warning(
            f"The reply did not end with a line for the ear ({len(reply)} characters)."
        )

    def note_unsent_result(self, event_data: dict) -> None:
        """Carry the notice for a reply whose line the run cut from its body.

        A voice turn that answers in prose is wrapped in the three fields before
        the Stop hook sees it, so `note_reply` is never reached: the line exists,
        but the model wrote none. `spoken_from_body` is the run's own record of
        that, so nothing here reads the text to know how the reply arrived.
        """
        if not self._is_enabled or not event_data.get("spoken_from_body"):
            return
        self.text = _UNSENT_RESULT_NOTICE
        shown = str(event_data.get("output") or "")
        logger.warning(
            "The turn asked for the final_result call and the reply came back "
            f"as text; the answer is shown ({len(shown)} characters)."
        )
