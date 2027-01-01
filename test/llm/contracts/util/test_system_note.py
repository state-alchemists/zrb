import pytest

from zrb.llm.contracts.util.system_note import is_nudge_note, is_system_note


@pytest.mark.parametrize(
    "text",
    [
        "[SYSTEM] wake up",
        "[SYSTEM NOTE] The user edited this tool call",
        "  [SYSTEM SUGGESTION]: batching",
        "[REMINDER, not typed by the user] Ask about the stand-up notes.",
        "[nudge 12:00, not typed by the user]",
    ],
)
def test_a_note_the_system_wrote_is_recognised(text):
    assert is_system_note(text)


@pytest.mark.parametrize(
    "text",
    [
        "please fix the build",
        "[SYSTEMATIC] review of the tree",
        "see [SYSTEM] in the log",
        "[REMINDER, typed by me]",
        "[not typed by the user\n] split across lines",
    ],
)
def test_text_a_person_could_type_is_not_a_system_note(text):
    assert not is_system_note(text)


def test_a_nudge_marker_is_a_nudge_note_and_a_system_marker_is_not():
    assert is_nudge_note("[REMINDER, not typed by the user] stand-up")
    assert not is_nudge_note("[SYSTEM NOTE] edited arguments")
    assert not is_nudge_note("please fix the build")
