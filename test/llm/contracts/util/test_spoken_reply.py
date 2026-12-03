"""`SpokenReply`: the two-field voice answer, and the block the harness writes.

The model no longer writes `<spoken>`; the harness does, from the fields. These
pin that rendered form — including the empty spoken line, which is silence
rather than a missing block — and the fact that the speech reader still sees
one closed block.
"""

from zrb.llm.contracts.util.spoken import shown_text, split_spoken
from zrb.llm.contracts.util.spoken_reply import SpokenReply, render_spoken_reply


def test_a_reply_renders_as_the_block_the_speech_feature_reads():
    rendered = render_spoken_reply(
        SpokenReply(
            spoken="😊 Fixed the parser.",
            body="`_KEY_RE` needed a character after the colon.",
        )
    )

    assert rendered == (
        "<spoken>😊 Fixed the parser.</spoken>\n\n"
        "`_KEY_RE` needed a character after the colon."
    )
    assert split_spoken(rendered) == (
        "😊 Fixed the parser.",
        "😊 Fixed the parser.\n\n`_KEY_RE` needed a character after the colon.",
    )


def test_the_rendered_block_is_always_closed():
    rendered = render_spoken_reply(SpokenReply(spoken="Done.", body="Detail."))

    assert rendered.count("<spoken>") == 1
    assert rendered.count("</spoken>") == 1
    assert rendered.index("</spoken>") < rendered.index("Detail.")


def test_an_empty_spoken_line_renders_as_silence_not_a_missing_block():
    rendered = render_spoken_reply(SpokenReply(spoken="", body="Only the screen."))

    assert rendered == "<spoken></spoken>Only the screen."
    assert split_spoken(rendered) == ("", "Only the screen.")


def test_an_empty_body_renders_only_the_block():
    rendered = render_spoken_reply(SpokenReply(spoken="Done.", body=""))

    assert rendered == "<spoken>Done.</spoken>"


def test_the_screen_sets_the_spoken_part_off_as_a_quote():
    rendered = render_spoken_reply(SpokenReply(spoken="Done.", body="Detail."))

    assert shown_text(rendered) == "> Done.\n\nDetail."
