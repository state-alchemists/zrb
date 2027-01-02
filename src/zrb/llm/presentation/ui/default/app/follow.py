"""Whether the transcript keeps following the newest output.

The pane pins its view to the cursor, so "following" means "the cursor is on the
last line". The append path can read that for itself: it moves the cursor when it
was at the tail and leaves it alone when it was not. The refresh loop cannot,
because it repaints after the text has already grown, when both answers look
alike. This keeps the answer from *before* the growth, and the wheel and the
paging keys write it back when the reader moves.

It also remembers whether anything landed while the reader was away from the
tail, which is what the "new output" pill on the transcript shows.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prompt_toolkit.widgets import TextArea


class OutputFollow:
    """What the refresh loop asks before it pulls the view to the bottom."""

    def __init__(self, following: bool = True) -> None:
        self.following = following
        self.unseen = False
        self._unseen_while_parked = False
        self._parked_cursor: int | None = None

    def record_append(self, was_at_tail: bool) -> None:
        """Remember the answer from before an append grew the text.

        An append the reader was not at the tail for is output they have not
        seen; one they were at the tail for is seen as it lands.
        """
        self.following = was_at_tail
        self.unseen = not was_at_tail

    def park_main(self, text_area: "TextArea") -> None:
        """The main transcript is about to leave the pane for a sub-agent's view.

        Remembers where the reader was in it, since the pane's cursor is the
        sub-agent's from here on, and carries over what they had not seen: the
        pill is not drawn over the sub-agent's own pane.
        """
        self._parked_cursor = (
            None if is_at_last_line(text_area) else text_area.buffer.cursor_position
        )
        self._unseen_while_parked = self.unseen
        self.unseen = False

    def record_parked_append(self) -> None:
        """Output landed in the main transcript while a sub-agent's view held the
        pane. Nothing is unseen until the main transcript is back on screen."""
        self._unseen_while_parked = True

    def restore_main(self, text_area: "TextArea") -> None:
        """The main transcript is back in the pane: put the reader where they were.

        A reader who was on the tail lands on the tail of what it has grown to;
        one who was reading further up stays there. What they had not seen, plus
        what arrived while it was parked, is unseen unless they are on the tail.
        """
        text = text_area.text
        cursor = len(text) if self._parked_cursor is None else self._parked_cursor
        text_area.buffer.cursor_position = min(cursor, len(text))
        self.following = is_at_last_line(text_area)
        self.unseen = self._unseen_while_parked and not self.following
        self._unseen_while_parked = False
        self._parked_cursor = None

    def note(self, text_area: "TextArea") -> None:
        """Remember whether *text_area* is on its last line."""
        self.following = is_at_last_line(text_area)
        if self.following:
            self.unseen = False

    def resume(self) -> None:
        """Follow again: a submitted message puts the reader back on the tail."""
        self.following = True
        self.unseen = False

    def has_unseen_below(self, text_area: "TextArea") -> bool:
        """Whether output landed below the reader, who has not got back to it.

        Reaching the last line by any route, a click included, counts as having
        seen it, so the answer clears itself rather than waiting for a handler.
        """
        if self.unseen and is_at_last_line(text_area):
            self.unseen = False
        return self.unseen

    def jump_to_tail(self, text_area: "TextArea") -> None:
        """Put the reader on the newest output, and follow it from there."""
        text_area.buffer.cursor_position = len(text_area.text)
        self.resume()


def is_at_last_line(text_area: "TextArea") -> bool:
    """Whether nothing follows the cursor, read off the raw string.

    The same test the append path uses: `cursor_position_row` would build a line
    index, an O(buffer) scan, and this runs on every streamed chunk.
    """
    return text_area.text.find("\n", text_area.buffer.cursor_position) == -1
