"""The throwaway document the transcript pane hands its buffer on every append.

`Buffer.set_document` reads only a document's text and cursor position; the
buffer keeps neither the object nor its line caches. A prompt_toolkit
`Document` nonetheless looks its text up in a process-wide cache keyed by the
string, which hashes the whole transcript, and a streamed chunk makes a new
transcript string every time. That hash was most of what an appended chunk cost
(about half a millisecond at 450 KB), for a lookup that can never hit. The
document built here skips the lookup and starts with empty caches.
"""

from __future__ import annotations

from prompt_toolkit.document import Document, _DocumentCache


class TranscriptDocument(Document):
    """A `Document` for text that is new every time: no shared-cache lookup."""

    __slots__ = ()

    def __init__(self, text: str, cursor_position: int) -> None:
        # `Document.__init__` is not called: it is the lookup being avoided.
        self._text = text
        self._cursor_position = cursor_position
        self._selection = None
        self._cache = _DocumentCache()
