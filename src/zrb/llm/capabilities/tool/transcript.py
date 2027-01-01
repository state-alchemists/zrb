"""The SearchTranscript tool: find what a recorded conversation actually said."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.util import transcript_search


@requires_purpose
def search_transcript(
    query: Annotated[
        str,
        Field(
            description=(
                "Words that must all appear in one exchange, matched whole and "
                "case-insensitively. 'deploy staging' finds an exchange saying both; "
                "'deploy' alone finds every mention."
            )
        ),
    ],
    limit: Annotated[
        int,
        Field(
            description=(
                f"Most exchanges to return, newest first. Defaults to "
                f"{transcript_search.DEFAULT_LIMIT}; anything above "
                f"{transcript_search.MAX_LIMIT} is cut to it."
            )
        ),
    ] = transcript_search.DEFAULT_LIMIT,
    purpose: Purpose = "",
) -> str:
    """Searches every recorded conversation for exchanges that say something.

    The memory store is derived: a note keeps what a session decided, not what it
    read or rejected. This reads the transcripts themselves — every conversation at
    once, including the ones this session never had — and never changes them. Each
    hit says the session, the position, the timestamp, who was speaking (user,
    reply, thinking, tool call, tool result) and where it is stored.

    Whole words only and no ranking by meaning: a reply that paraphrases the query
    is a miss, so search the words the text would use. A large history is slow
    because every file is read on the call, so keep the query narrow.
    """
    return transcript_search.format_result(transcript_search.search(query, limit=limit))


search_transcript.__name__ = "SearchTranscript"
# Reading the conversation record: the tool opens the transcripts and never writes.
tag(search_transcript, Capability.READ)
