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
    assert "Write `I` only when the decision is the assistant's" in text
    assert "the reason the turn gave for it" in text
    assert "never as `I`" in text


def test_the_prompt_tells_the_reviewer_to_read_the_file():
    """A return arrives cut at both ends, so a claim about what a file holds has
    to be checked against the file. The reviewer carries `Read` for that, and a
    tool nobody is told to use is a tool paid for in every prompt and never run."""
    text = get_prompt("memory_reviewer")
    assert "`Read` the file" in text
    assert "cuts each return at both ends" in text


def test_the_prompt_revises_the_write_the_turn_already_made():
    """A turn that called `Remember` leaves the call in the transcript, and filing
    beside it is how one subject came to hold two files."""
    text = get_prompt("memory_reviewer")
    assert "revise **that id**" in text
    assert "reply `skip`" in text


def test_the_prompt_defers_a_full_day_to_the_note():
    """The rewrite of a full day is spelled out by the note, with the digest and
    the threshold it needs, on the turn it is due; the prompt only points there,
    so the procedure is read when it applies and not on every turn."""
    text = get_prompt("memory_reviewer")
    assert "When the note says the page is full, follow the note" in text
    assert 'body_mode="w"' not in text


def test_the_prompt_asks_the_turn_before_it_skips():
    """Skipping was the reviewer's starting point, and the judge found loops and
    corrections missed on almost half the turns. The check names each of them."""
    text = get_prompt("memory_reviewer")
    assert "an answer you reach, not one you start from" in text
    assert "Did a loop your note names close, move, or get put off?" in text
    assert "Did the turn leave something owed" in text
    assert "Did the user correct the assistant" in text
    assert "a loop does not stand in for the fact learned on the way to it" in text


def test_the_prompt_opens_and_moves_a_loop():
    """A loop's claim that still names the old state reads as true. Editing only
    the reason leaves it so, and a thread the user put off is not done."""
    text = get_prompt("memory_reviewer")
    assert "Open one when the turn leaves a thread hanging" in text
    assert "is open, not done" in text
    assert "rewrite its claim under the same id" in text
    assert "Changing only its `reason` leaves it wrong" in text


def test_the_prompt_keeps_motive_and_pronoun_out_of_the_record():
    text = get_prompt("memory_reviewer")
    assert "A motive, a habit or a feeling the turn did not show is invented" in text
    assert "a name is not evidence of one" in text


def test_the_prompt_names_only_context_the_reviewer_is_given():
    """The reviewer sees the transcript, the note and the store. A rule that
    defers to a persona or `AGENTS.md` it never receives is one it cannot apply."""
    text = get_prompt("memory_reviewer")
    assert "persona" not in text
    assert "AGENTS.md" not in text


def test_the_prompt_holds_a_yes_to_the_turn_evidence():
    """The assistant's own account is not a source, and a skipped turn writes
    no diary paragraph or handover either."""
    text = get_prompt("memory_reviewer")
    assert "A yes still has to be shown in the turn" in text
    assert "The assistant's own account of what happened is not evidence" in text
    assert "with no diary paragraph and no handover change" in text


def test_a_durable_fact_outside_the_four_questions_is_not_skipped():
    """The four questions catch loops and corrections; a fact the user stated
    about themselves answers none of them and is still in the table."""
    text = get_prompt("memory_reviewer")
    assert "If every answer is no and nothing in the table below is durable" in text


def test_the_prompt_batches_the_writes_to_save_rounds():
    """A write round re-reads the whole transcript; a long body buys nothing."""
    text = get_prompt("memory_reviewer")
    assert "Make every `Remember` and `Forget` call in one response" in text
    assert "goes in `body`, and nothing more" in text


def test_a_loop_moves_only_on_the_turn_evidence():
    """A loop the turn only mentions is not rewritten, and a merge the
    transcript does not show is never recorded."""
    text = get_prompt("memory_reviewer")
    assert "A loop moves only when the turn shows its state changed" in text
    assert "a new commit or tag on the remote" in text
    assert "A thread the turn only mentions, or one it only asks about" in text
    assert "Never record a merge, a close or a state change" in text


def test_the_remember_cap_is_per_review_run_not_per_turn():
    """The owner's cap is five `Remember` calls for the whole run: a batch of
    several turns must not read as five per turn."""
    text = get_prompt("memory_reviewer")
    assert (
        "more than five `Remember` calls in this review, across all the turns shown"
        in text
    )
    assert "for one turn" not in text


def test_the_prompt_scopes_a_claim_to_its_evidence():
    """The user named six branches as Claude Code's; the stored claim read as a
    rule about the `fix/` prefix, which a later session would act on. A claim is
    read alone, so it carries the instances, the repository and the day."""
    text = get_prompt("memory_reviewer")
    assert "scope it exactly as the evidence does" in text
    assert "never a rule about the `fix/` prefix" in text
    assert "Never widen a claim past its evidence" in text


def test_the_prompt_asks_whether_a_stored_claim_went_stale():
    """Claims about open PRs and blocked loops stayed active for months because
    no question asked the reviewer to retire what a turn disproved."""
    text = get_prompt("memory_reviewer")
    assert "Ask the turn five things" in text
    assert "Did the turn show a stored claim is no longer true" in text
    assert 'Forget(id, "stale")' in text
