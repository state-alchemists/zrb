"""The reply a voice session returns: the ear's line, the screen's body, a tone.

A voice turn returns this model rather than a `<spoken>` marker inside one
string, so the three parts cannot be missing from a reply the turn accepts:
`spoken` is heard, `body` is shown, and `emotion` names the voice. A marker
would let an unclosed block read the detail aloud. A field may still be empty
— that is the model saying there is nothing to say, or no tone to name, and
`spoken=""` is silence rather than a block that was never closed. The run
passes `spoken` and `emotion` to the Stop hook and renders the reply where the
answer was; no marker is written or parsed on the live path.

Older sessions and transcripts still hold `<spoken>` blocks. `split_spoken` and
`shown_text` keep reading them for replay; this module is only for new replies.
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Literal, get_args

from pydantic import BaseModel, Field, field_validator

from zrb.llm.contracts.util.capabilities import model_capabilities

if TYPE_CHECKING:
    from zrb.llm.engine.agent.types import Model

logger = logging.getLogger(__name__)

#: The emotion2vec labels the voice map and the avatar know.
SpokenEmotion = Literal["", "happy", "sad", "angry", "surprised", "relaxed", "neutral"]

#: The same labels as values. Read from the type, so the schema the model is
#: offered and the set the validator accepts cannot drift apart.
_EMOTIONS = frozenset(get_args(SpokenEmotion))

#: The tool pydantic-ai names a single model-valued output. The screen hides it,
#: and the run rewrites it into the answer the ear and the screen read.
OUTPUT_TOOL_NAME = "final_result"


class SpokenReply(BaseModel):
    """Answer the user here: the line for the ear, the body for the screen, the tone.

    This is the answer, not a note about it — call it once, at the end of the
    turn, and put the whole reply in these fields. A reply written as plain text
    is shown and not read aloud.
    """

    spoken: str = Field(
        description=(
            "What the listener hears: one to three plain sentences, no markdown, "
            "paths, code or emoji, numbers written the way they are said ("
            "'four oh oh oh', not '4.0.0'). This is the answer, not a trailer for "
            "the screen, and anything the listener must know or answer belongs "
            "in it: a question asked only in the body was never asked. Leave it "
            "empty only when nothing is to be read aloud."
        )
    )
    body: str = Field(
        description=(
            "Everything the screen shows below the quoted spoken line: the full "
            "answer with any code, tables, paths, commands or detail. It stands "
            "on its own, so it must not point at the spoken line or repeat it."
        )
    )
    emotion: SpokenEmotion = Field(
        default="",
        description=(
            "The voice's tone: happy, sad, angry, surprised, relaxed or neutral. "
            "Empty uses the reply's ordinary voice."
        ),
    )

    @field_validator("emotion", mode="before")
    @classmethod
    def _keep_a_known_emotion(cls, value: object) -> object:
        """A tone the voice map does not know is no tone, not a failed reply.

        The tone is cosmetic — the voice, the avatar's expression — so nothing
        written here may gate the answer. Left to the type, `"joy"` or
        `"worried"` fails validation, and the cost of that is the whole reply
        generated a second time, prompt and all; `null` fails the same way,
        which is how a model writes "no tone" when nothing constrains its
        decoding. Any other value at all is dropped too: the field has one
        job, and a reply is never worth a second generation for it.

        A word the map does not know is written down, because a model that
        keeps naming one is a prompt to fix; `null` is not, since it already
        says what the empty field says.
        """
        if value is None:
            return ""
        if not isinstance(value, str):
            logger.warning(
                f"The reply named its tone as {value!r}; the ordinary voice is used."
            )
            return ""
        word = value.strip().lower()
        if word in _EMOTIONS:
            return word
        if word:
            logger.warning(
                "The reply named a tone the voice map does not know "
                f"({value!r}); the ordinary voice is used."
            )
        return ""


#: How much of a prose reply's opening the ear is given. Long enough for the
#: answer's first thought, short enough that a wall of text is not a monologue.
SPOKEN_FROM_BODY_MAX_CHARS = 400

#: Lines a paragraph opens with when it is not prose: a table, a heading, a
#: fence, a bullet, a quote. Read aloud, these arrive as punctuation the
#: listener has no use for.
_NON_PROSE_STARTS = ("|", "#", "`", "- ", "* ", "> ")

#: A paragraph that opens indented is a code block. Its marker is whitespace, so
#: it is tested before the strip that every other prefix survives.
_INDENTED_STARTS = ("    ", "\t")

#: A URL the speech cleaner drops whole, leaving a paragraph that held only one
#: with nothing to say. Matched here rather than imported: the cleaner lives in
#: the speech layer, which imports this one.
_URL_ONLY_RE = re.compile(r"<?https?://\S+>?")

#: A word: one letter or digit outside the URL above. What is left to read.
_WORD_RE = re.compile(r"[^\W_]+")


def voice_output_type(
    has_speech: bool, model: "str | Model | None"
) -> "type[SpokenReply] | type[str]":
    """The output spec a turn's agent is built with.

    A speech-enabled turn asks for the three fields, and on a model that obeys
    that ask the shape is a condition of the turn completing. Text is a legal
    answer beside it only where a prose reply is expected: on an endpoint that
    takes the forced call and ignores it, and on a model whose profile says a
    call cannot be forced at all. There the ask buys nothing, and a prose reply
    would otherwise be generated a second time rather than read.

    Adding `str` everywhere would be worse than it looks: text in the output
    spec sets pydantic-ai's ``allow_text_output``, and that flag is what
    resolves ``tool_choice`` to ``auto`` — so on a provider that honours the
    ask, the turn would stop asking for the shape at all.
    """
    if not has_speech:
        return str
    if _is_text_answer_possible(model):
        # The union is a value pydantic-ai accepts and its OutputSpec type does
        # not model, the same gap `create_agent` casts over.
        return SpokenReply | str  # pyright: ignore[reportReturnType]
    return SpokenReply


def _is_text_answer_possible(model: "str | Model | None") -> bool:
    """Whether *model* may answer a shaped turn in prose, however it is asked."""
    profile = getattr(model, "profile", None)
    if profile is not None and not profile.get("supports_forced_tool_choice", True):
        return True
    return model_capabilities.get(model).supports_forced_tool_choice is False


def reply_from_body(body: str) -> SpokenReply:
    """A reply that came back as text, in the shape the rest of the turn reads.

    The model answered in prose where a voice turn asked for the three fields.
    Nothing in that text names a line for the ear, so the record leaves `spoken`
    empty: quoting a sentence the model did not write as the ear's line would
    put it on screen twice. `spoken_line_from_body` is what the turn speaks
    instead, from the same text and without repeating it.
    """
    return SpokenReply(spoken="", body=body, emotion="")


def spoken_line_from_body(body: str) -> str:
    """The opening of a prose reply, as the line the ear is given.

    A voice turn that answered in prose wrote no line for the ear, and silence
    is not the fallback: reading the opening keeps the answer heard, and stops
    the voice at a paragraph boundary so a table or a code block at the top of
    a reply is not spelled out.

    A paragraph is skipped when the cleaning the voice gives it would leave
    nothing to say — a rule, a bare URL — and when its cut leaves nothing either,
    so the line returned is one that will reach the ear rather than a string the
    speaker finds empty. A body with no such paragraph answers `""`, and the
    caller leaves the voice fields unset.
    """
    for paragraph in body.split("\n\n"):
        if paragraph.lstrip("\n").startswith(_INDENTED_STARTS):
            continue
        text = paragraph.strip()
        if not text or text.startswith(_NON_PROSE_STARTS):
            continue
        if not _is_speakable(text):
            continue
        line = _cut_at_sentence(text, SPOKEN_FROM_BODY_MAX_CHARS)
        if line:
            return line
    return ""


def _is_speakable(text: str) -> bool:
    """Whether *text* still holds a word once the voice takes its markup away."""
    return bool(_WORD_RE.search(_URL_ONLY_RE.sub(" ", text)))


def _cut_at_sentence(text: str, limit: int) -> str:
    """*text*, shortened for the ear at a boundary a listener can follow.

    At the last sentence end that fits inside *limit*; failing that, at the last
    word that fits, because a voice cut mid-word says a syllable that is not a
    word. A run with neither — no stop and no space — is cut at the limit. The
    word cut can strip to nothing when everything before its last space is
    punctuation, and then this answers `""`: there is no line here, which is not
    the same as a line of spaces.
    """
    if len(text) <= limit:
        return text
    head = text[:limit]
    last_end = max(head.rfind(". "), head.rfind("? "), head.rfind("! "))
    if last_end > 0:
        return head[: last_end + 1]
    last_space = head.rfind(" ")
    if last_space > 0:
        return head[:last_space].rstrip(" ,;:")
    return head


def render_spoken_reply(reply: SpokenReply) -> str:
    """*reply* as the one text the screen, the transcript and replay read.

    The spoken line stays in it, quoted above a rule: it is half of what the
    user got, and a transcript that drops it leaves the answer's first sentence
    nowhere. The body follows the rule, so the part for the eye is set off from
    the part for the ear rather than merged into it.

    An empty `spoken` is silence, and only the body is written; an empty `body`
    writes only the quote. A blank line before the rule keeps a markdown
    renderer from reading it as a heading underline.
    """
    return _render_spoken_parts(reply.spoken, reply.body)


def render_output_call(args: object) -> str | None:
    """The answer a stored output call carries, as the screen reads it.

    A voice turn's record holds the model's `final_result` call, and a call part
    has no `content` for a reader to show. Its arguments are the reply:
    `spoken` is the line above the rule and `body` the text below it, laid out
    exactly as a live turn laid it out.

    Arguments arrive as a mapping, or as the JSON text a provider streamed. A
    call naming neither field is not an answer, so it is `None` and the reader
    draws the tool call it is. A call naming both empty is an answer with
    nothing in it: the empty text, and no tool call beside it.
    """
    fields = _output_call_fields(args)
    if fields is None:
        return None
    return _render_spoken_parts(*fields)


def describe_output_call(args: object, tool_name: str = OUTPUT_TOOL_NAME) -> str:
    """The output call as the tool call it is, for a reader that is not the screen.

    The screen renders a reply; everything else reads the call, so a Stop hook
    or a snapshot can tell that the answer was sent as `final_result` rather
    than written as prose. The arguments are compact JSON, the shape the model
    wrote them in; streamed JSON text is decoded first so it is not quoted twice.
    """
    mapping = _output_call_mapping(args)
    payload = mapping if mapping is not None else args
    written = json.dumps(payload, ensure_ascii=False, default=str)
    return f"{tool_name}({written})"


def _render_spoken_parts(spoken: str, body: str) -> str:
    """The two reply fields as one text: the line quoted above a rule, the body below."""
    spoken = spoken.strip()
    body = body.strip()
    if not spoken:
        return body
    quote = "\n".join(f"> {line}" if line else ">" for line in spoken.split("\n"))
    if not body:
        return quote
    return f"{quote}\n\n---\n\n{body}"


def _output_call_fields(args: object) -> "tuple[str, str] | None":
    """The `spoken` and `body` an output call names, or None when it names neither."""
    mapping = _output_call_mapping(args)
    if mapping is None:
        return None
    spoken, body = mapping.get("spoken"), mapping.get("body")
    if not isinstance(spoken, str) and not isinstance(body, str):
        return None
    return (
        spoken if isinstance(spoken, str) else "",
        body if isinstance(body, str) else "",
    )


def _output_call_mapping(args: object) -> "dict[str, object] | None":
    """*args* as a mapping, whether they arrive mapped or as streamed JSON text."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return None
    return args if isinstance(args, dict) else None
