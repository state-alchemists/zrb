"""`SpokenReply`: the three fields a voice turn returns.

The model writes no marker: the ear's line, the screen's body and the tone are
fields, so a forgotten close cannot read the body aloud. These pin the shape
and the emotion names the voice map knows.
"""

import pytest
from pydantic import ValidationError

from zrb.llm.contracts.util.spoken_reply import SpokenReply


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
