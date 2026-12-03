"""The reply a voice session returns: the ear's line, the screen's body, a tone.

Speech used to be a `<spoken>` block inside one string, and the model had to
close it. A forgotten close read the detail aloud. When speech is on the agent
returns this model instead, so the three parts are fields the model cannot
leave half-written: `spoken` is heard, `body` is shown, and `emotion` names the
voice. The run passes `spoken` and `emotion` to the Stop hook and puts `body`
where the answer was; no marker is written or parsed on the live path.

Old sessions and transcripts still hold `<spoken>` blocks. `split_spoken` and
`shown_text` keep reading them for replay; this module is only for new replies.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

#: The emotion2vec labels the voice map and the avatar know.
SpokenEmotion = Literal["", "happy", "sad", "angry", "surprised", "relaxed", "neutral"]

#: The tool pydantic-ai names a single model-valued output. The screen hides it,
#: and the run rewrites it into the answer the ear and the screen read.
OUTPUT_TOOL_NAME = "final_result"


class SpokenReply(BaseModel):
    """What a voice session's agent returns: the ear's line, the body, the tone.

    The field descriptions are the model's instructions, so they say what each
    one is for rather than naming the code that reads it.
    """

    spoken: str = Field(
        description=(
            "What the listener hears: one to three plain sentences, no markdown, "
            "paths, code or emoji. This is the answer, not a trailer for the "
            "screen. Leave it empty only when nothing is to be read aloud."
        )
    )
    body: str = Field(
        description=(
            "Everything the screen shows: the full answer with any code, tables, "
            "paths, commands or detail. It stands on its own, so it must not point "
            "at the spoken line or repeat it."
        )
    )
    emotion: SpokenEmotion = Field(
        default="",
        description=(
            "The voice's tone: happy, sad, angry, surprised, relaxed or neutral. "
            "Empty uses the reply's ordinary voice."
        ),
    )
