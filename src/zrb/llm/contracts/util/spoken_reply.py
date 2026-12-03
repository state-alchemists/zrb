"""The structured reply a voice session can ask for instead of a marked string.

A reply is normally one string whose `<spoken>` block a model has to close. When
the structured-reply setting is on, the agent returns a `SpokenReply`
instead: the ear's line and the screen's body are two fields, so a forgotten
marker cannot swallow the detail, and the harness writes the block itself.

The rendered form is still the string the rest of zrb reads, because the speech
feature, the transcript and the history are built around it:

    <spoken>😊 The parser is fixed.</spoken>

    `_KEY_RE` required a character after the colon...

`render_spoken_reply` is that one-way conversion. A body that itself contains
`<spoken>` is the one shape this cannot disambiguate: the scanner reads it as a
marker, so a reply about the syntax has to fence it, exactly as a written reply
does today.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from zrb.llm.contracts.util.spoken import CLOSE_TAG, OPEN_TAG

#: The tool pydantic-ai names a single model-valued output. The screen hides it,
#: and the run rewrites it into the answer both it and the ear read.
OUTPUT_TOOL_NAME = "final_result"


class SpokenReply(BaseModel):
    """What a voice session's agent returns: the ear's line and the screen's body.

    The field descriptions are the model's instructions, so they say what each
    one is for rather than naming the code that reads it.
    """

    spoken: str = Field(
        description=(
            "What the listener hears: one to three plain sentences, no markdown, "
            "paths or code, opening with the single emoji for the reply's emotion. "
            "This is the answer, not a trailer for the screen. Leave it empty only "
            "when nothing is to be read aloud."
        )
    )
    body: str = Field(
        description=(
            "Everything the screen shows: the full answer with any code, tables, "
            "paths, commands or detail. It stands on its own, so it must not point "
            "at the spoken line or repeat it."
        )
    )


def render_spoken_reply(reply: SpokenReply) -> str:
    """*reply* as the string the transcript, history and speech feature read.

    An empty *spoken* still writes an empty block: that is the model saying
    nothing is for the ear, which is not the same as opening no block at all.
    """
    spoken = reply.spoken.strip()
    body = reply.body.strip()
    block = f"{OPEN_TAG}{spoken}{CLOSE_TAG}"
    if not body:
        return block
    if not spoken:
        # No block to set off, and no blank line to leave behind on screen:
        # the empty block is the ear's silence, and the body follows it.
        return f"{block}{body}"
    return f"{block}\n\n{body}"
