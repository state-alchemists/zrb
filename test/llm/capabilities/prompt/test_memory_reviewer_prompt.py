"""Every `Remember(...)` the reviewer prompt shows is a call the tool accepts.

The prompt is the model's only view of the tool surface, and a model that
follows an example literally must not get a validation error for it. `id` is
required on every call, including an append to an existing day.
"""

import inspect
import re

from zrb.llm.capabilities.tool.memory import remember
from zrb.llm.contracts.shared.prompt_text import get_prompt

_CALL = re.compile(r"Remember\(([^)]*)\)")


def _examples() -> "list[str]":
    return _CALL.findall(get_prompt("memory_reviewer"))


def test_the_prompt_shows_at_least_one_remember_call():
    """The guard below is worthless if the pattern stops matching the prompt."""
    assert _examples()


def test_every_remember_example_names_the_date():
    for arguments in _examples():
        assert "id=" in arguments, arguments


def test_every_remember_example_uses_a_parameter_the_tool_has():
    accepted = set(inspect.signature(remember).parameters)
    for arguments in _examples():
        named = set(re.findall(r"(\w+)\s*=", arguments))
        assert named <= accepted, f"unknown parameter in Remember({arguments})"


def test_the_prompt_bends_the_pronoun_and_keeps_the_reason():
    """A decision is the assistant's and reads as "I"; a project fact narrated the
    same way is a lie in its voice. The reason stays either way."""
    text = get_prompt("memory_reviewer")
    assert "when the decision is the assistant's" in text
    assert "the reason the turn gave for it" in text
    assert "A fact narrated as `I` is a lie" in text


def test_the_prompt_tells_the_reviewer_to_read_the_file():
    """A return arrives cut at both ends, so a claim about what a file holds has
    to be checked against the file. The reviewer carries `Read` for that, and a
    tool nobody is told to use is a tool paid for in every prompt and never run."""
    text = get_prompt("memory_reviewer")
    assert "`Read` it rather than trusting the return" in text
    assert "an edit made after the call in the transcript is still visible" in text


def test_the_prompt_revises_the_write_the_turn_already_made():
    """A turn that called `Remember` leaves the call in the transcript, and filing
    beside it is how one subject came to hold two files."""
    text = get_prompt("memory_reviewer")
    assert "revise **that id**" in text
    assert "reply `skip`" in text


def test_the_prompt_says_a_full_day_is_written_back():
    """A day that fills its page is still written back.

    The reviewer appends without ever seeing the day, so the page being full is a
    refusal it cannot read; the hook hands the body over and the prompt has to say
    what to do with it. The rewrite lands under the point where the day is
    compacted, not merely under the cap: fitting just under the cap frees nothing,
    and the next append is refused against the same wall.
    """
    text = get_prompt("memory_reviewer")
    assert "A day is compacted before it is full" in text
    assert 'body_mode="w"' in text
    assert "drop the weakest paragraph" in text
    assert "under that point, not merely under the page's cap" in text


def test_the_prompt_asks_the_turn_before_it_skips():
    """Skipping was the reviewer's starting point, and the judge found loops and
    corrections missed on almost half the turns. The check names each of them."""
    text = get_prompt("memory_reviewer")
    assert "an answer you reach, not one you start from" in text
    assert "Did a loop your note names close, move, or get put off?" in text
    assert "Did the turn leave something owed" in text
    assert "Did the user correct the assistant" in text
    assert "the loop does not stand in for that fact: write both" in text


def test_the_prompt_opens_and_moves_a_loop():
    """A loop's claim that still names the old state reads as true. Editing only
    the reason leaves it so, and a thread the user put off is not done."""
    text = get_prompt("memory_reviewer")
    assert "Open one when the turn leaves a thread hanging" in text
    assert "is open, not done" in text
    assert "rewrite its claim under the same id" in text
    assert "changing only its `reason` leaves it wrong" in text


def test_the_prompt_keeps_motive_and_pronoun_out_of_the_record():
    text = get_prompt("memory_reviewer")
    assert "A motive, a habit or a feeling the turn did not show is invented" in text
    assert "a name is not evidence of one" in text


def test_the_prompt_holds_a_yes_to_the_turn_evidence():
    """The assistant's own account is not a source, and a skipped turn writes
    no diary paragraph or handover either."""
    text = get_prompt("memory_reviewer")
    assert "A yes still has to be shown in the turn" in text
    assert "The assistant's own account of what happened is not evidence" in text
    assert "with no diary paragraph and no handover change" in text


def test_the_prompt_batches_the_writes_to_save_rounds():
    """A write round re-reads the whole transcript; a long body buys nothing."""
    text = get_prompt("memory_reviewer")
    assert "Make all your writes in one response" in text
    assert "Each extra round re-reads the whole transcript" in text
    assert "Keep `body` to the quote or the command line that proves the claim" in text


def test_a_loop_moves_only_on_the_turn_evidence():
    """A loop the turn only mentions is not rewritten or unpinned, and a
    merge the transcript does not show is never recorded."""
    text = get_prompt("memory_reviewer")
    assert "A loop moves only when the turn shows its state changed" in text
    assert "do not rewrite it, unpin it, or change only its timestamp" in text
    assert "Never record a merge, a close or a state change" in text
