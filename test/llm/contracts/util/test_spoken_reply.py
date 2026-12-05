"""`SpokenReply`: the three fields a voice turn returns.

The model writes no marker: the ear's line, the screen's body and the tone are
fields, so a forgotten close cannot read the body aloud. These pin the shape
and the emotion names the voice map knows.
"""

from unittest.mock import MagicMock

from pydantic_ai import Agent
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.models.test import TestModel

from zrb.llm.contracts.util.spoken_reply import (
    OUTPUT_TOOL_NAME,
    SPOKEN_FROM_BODY_MAX_CHARS,
    SpokenReply,
    describe_output_call,
    render_output_call,
    render_spoken_reply,
    spoken_line_from_body,
    voice_output_type,
)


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


def test_an_emotion_the_voice_map_does_not_know_is_the_ordinary_voice():
    """The tone is cosmetic, so a word outside the six must not gate the answer:
    left to the type it fails validation, and the cost is the whole reply
    generated a second time, prompt and all."""
    reply = SpokenReply.model_validate(
        {"spoken": "Done.", "body": "Detail.", "emotion": "triumphant"}
    )

    assert reply.emotion == ""


def test_a_known_emotion_is_kept_whatever_case_it_arrives_in():
    reply = SpokenReply.model_validate(
        {"spoken": "Done.", "body": "Detail.", "emotion": " Happy "}
    )

    assert reply.emotion == "happy"


def test_no_tone_at_all_is_the_ordinary_voice():
    """`null` is how a model writes "no tone" when nothing constrains its
    decoding, and it must not cost a second generation either."""
    reply = SpokenReply.model_validate(
        {"spoken": "Done.", "body": "Detail.", "emotion": None}
    )

    assert reply.emotion == ""


def test_the_emotion_schema_still_offers_the_six_words():
    """Dropping an unknown word is not the same as asking for any word: the model
    is still told which ones the voice map can use."""
    schema = SpokenReply.model_json_schema()

    assert schema["properties"]["emotion"]["enum"] == [
        "",
        "happy",
        "sad",
        "angry",
        "surprised",
        "relaxed",
        "neutral",
    ]


def test_the_output_call_pydantic_ai_makes_is_the_one_zrb_hides():
    """zrb hides the `final_result` call and rewrites it into the answer. The
    name is pydantic-ai's, not zrb's, so it is checked against a real run: a
    rename there would silently un-hide the call and leave the answer in the
    history as a tool exchange."""
    agent = Agent(TestModel(), output_type=SpokenReply)

    result = agent.run_sync("Say hello.")

    calls = [
        part.tool_name
        for message in result.all_messages()
        for part in getattr(message, "parts", [])
        if isinstance(part, ToolCallPart)
    ]
    assert calls == [OUTPUT_TOOL_NAME]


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


def test_a_stored_output_call_renders_as_the_answer_it_carried():
    """A voice turn's record holds the call, so a reader that shows the answer
    reads its arguments rather than a `content` a call part does not have."""
    rendered = render_output_call(
        {"spoken": "The parser is fixed.", "body": "`_KEY_RE` was wrong."}
    )

    assert rendered == "> The parser is fixed.\n\n---\n\n`_KEY_RE` was wrong."


def test_stored_arguments_streamed_as_json_render_the_same_answer():
    """A provider streams the call's arguments as text, and a stored part may
    keep them that way."""
    rendered = render_output_call('{"spoken": "Done.", "body": "Detail."}')

    assert rendered == "> Done.\n\n---\n\nDetail."


def test_a_stored_silent_reply_renders_the_body_alone():
    assert render_output_call({"spoken": "", "body": "Detail."}) == "Detail."


def test_a_call_naming_no_reply_field_is_not_an_answer():
    """The reader draws such a call as the tool call it is rather than as an
    empty answer."""
    assert render_output_call({"path": "src/zrb"}) is None
    assert render_output_call("not json") is None
    assert render_output_call(None) is None


def test_a_stored_call_with_every_field_empty_is_an_empty_answer():
    """The model may say there is nothing to say; that reply is an answer with
    no text, not a tool call to draw."""
    assert render_output_call({"spoken": "", "body": "", "emotion": ""}) == ""


def test_a_stored_call_is_described_as_the_call_it_was():
    """Nothing outside the screen reads a rendering: a Stop hook and a snapshot
    are told the answer was sent as `final_result`."""
    described = describe_output_call(
        {"spoken": "Done.", "body": "Detail.", "emotion": "happy"}
    )

    assert described == (
        'final_result({"spoken": "Done.", "body": "Detail.", "emotion": "happy"})'
    )


def test_streamed_json_args_are_described_without_double_encoding():
    """A provider may store `args` as JSON text; describing it yields the same
    compact JSON object rather than a quoted string inside quotes."""
    described = describe_output_call('{"spoken": "Done.", "body": "Detail."}')

    assert described == 'final_result({"spoken": "Done.", "body": "Detail."})'


def test_a_prose_reply_is_read_from_its_opening():
    """A reply written as prose names no line for the ear; the fallback is what a
    reply without a block has always had, not silence."""
    assert (
        spoken_line_from_body("Main is clean and green.") == "Main is clean and green."
    )


def test_the_opening_skips_a_table_or_a_heading():
    """The first paragraph is not always prose, and a table read aloud is
    punctuation the listener has no use for."""
    body = "| file | change |\n| --- | --- |\n\n## What moved\n\nThree files changed."

    assert spoken_line_from_body(body) == "Three files changed."


def test_the_opening_skips_an_indented_code_block():
    """An indented block is a code block, and its marker is the indentation
    itself — the strip a prefix test needs would erase it."""
    body = "    import os\n    print(os.getcwd())\n\nThat command lists the folder."

    assert spoken_line_from_body(body) == "That command lists the folder."


def test_the_opening_skips_a_paragraph_that_cleans_to_nothing():
    """A rule or a bare URL passes the shape checks and says nothing once the
    voice takes the markup away; chosen, it would silence the whole turn."""
    body = "---\n\nhttps://example.com/report\n\nMain is clean and green."

    assert spoken_line_from_body(body) == "Main is clean and green."


def test_a_long_opening_is_cut_at_a_sentence_end():
    line = spoken_line_from_body(("A sentence that goes on. " * 30).strip())

    assert len(line) <= SPOKEN_FROM_BODY_MAX_CHARS
    assert line.endswith(".")


def test_a_long_opening_without_a_sentence_end_stops_at_a_word():
    """The voice is never handed half a word: with no stop inside the limit,
    the cut retreats to the last word that fits."""
    line = spoken_line_from_body("alpha " * 80)

    assert len(line) <= SPOKEN_FROM_BODY_MAX_CHARS
    assert line.endswith("alpha")


def test_a_cut_that_strips_to_nothing_tries_the_next_paragraph():
    """The word cut trims punctuation off its tail, and a head that is all
    punctuation trims to nothing. A guard rather than a common reply: it takes a
    word running past the limit behind a punctuation-only opening. Left unread,
    the turn reports no prose in the body and reads the whole reply aloud."""
    body = ", ; : " + "x" * 450 + "\n\nMain is clean and green."

    assert spoken_line_from_body(body) == "Main is clean and green."


def test_a_body_with_nothing_to_read_is_silent():
    assert spoken_line_from_body("| file | change |") == ""


def test_a_text_turn_asks_for_text():
    assert voice_output_type(False, "openai:gpt-4o") is str


def test_a_voice_turn_asks_for_the_shape_alone_on_a_model_that_obeys():
    """Text beside the shape sets `allow_text_output`, which resolves
    `tool_choice` to `auto` — so a model that honours the ask must keep asking
    for the call, and `str` is not in its spec."""
    assert voice_output_type(True, "openai:gpt-4o") is SpokenReply


def test_a_voice_turn_accepts_text_where_the_ask_is_ignored():
    """The Ollama cloud tier takes the forced call and answers in prose anyway,
    so the reply has to be accepted rather than paid for twice."""
    assert voice_output_type(True, "ollama:deepseek-v4.1-flash:cloud") == (
        SpokenReply | str
    )


def test_a_model_that_cannot_take_a_forced_call_accepts_text():
    model = MagicMock()
    model.profile = {"supports_forced_tool_choice": False}

    assert voice_output_type(True, model) == SpokenReply | str
