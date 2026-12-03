"""`SpokenReply`: the three fields a voice turn returns.

The model writes no marker: the ear's line, the screen's body and the tone are
fields, so a forgotten close cannot read the body aloud. These pin the shape
and the emotion names the voice map knows.
"""

import pytest
from pydantic import ValidationError

from zrb.llm.contracts.util.spoken_reply import SpokenReply, render_spoken_reply


def test_the_three_fields_are_carried_together():
    reply = SpokenReply(
        spoken="The parser is fixed.",
        body="`_KEY_RE` needed a character after the colon.",
        emotion="happy",
    )

    assert reply.spoken == "The parser is fixed."
    assert reply.body == "`_KEY_RE` needed a character after the colon."
    assert reply.emotion == "happy"


def test_an_empty_emotion_is_the_ordinary_voice():
    assert SpokenReply(spoken="Done.", body="Detail.").emotion == ""


def test_an_emotion_the_voice_map_does_not_know_is_refused():
    with pytest.raises(ValidationError):
        SpokenReply(spoken="Done.", body="Detail.", emotion="triumphant")


def test_an_empty_spoken_line_is_a_value_not_a_missing_field():
    reply = SpokenReply(spoken="", body="Only the screen.")

    assert reply.spoken == ""
    assert reply.body == "Only the screen."


def test_the_rendered_reply_quotes_what_was_said_above_the_body():
    """The spoken line is half of what the user got, so the transcript keeps
    it: quoted, set off from the screen's part by a rule."""

    rendered = render_spoken_reply(
        SpokenReply(spoken="The parser is fixed.", body="`_KEY_RE` was wrong.")
    )

    assert rendered == "> The parser is fixed.\n\n---\n\n`_KEY_RE` was wrong."


def test_a_multi_line_spoken_line_stays_one_quote():
    rendered = render_spoken_reply(
        SpokenReply(spoken="The parser is fixed.\nNothing left to decide.", body="")
    )

    assert rendered == "> The parser is fixed.\n> Nothing left to decide."


def test_silence_renders_the_body_alone():
    """An empty `spoken` is the model saying nothing is for the ear."""

    assert render_spoken_reply(SpokenReply(spoken="", body="Detail.")) == "Detail."


def test_an_empty_body_renders_the_quote_alone():
    assert render_spoken_reply(SpokenReply(spoken="Done.", body="")) == "> Done."


def test_both_empty_render_nothing():
    assert render_spoken_reply(SpokenReply(spoken="", body="")) == ""
