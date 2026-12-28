"""One belief, two ids: the comparison at the door."""

from zrb.llm.contracts.memory.duplicates import find_duplicate
from zrb.llm.contracts.memory.model import Fact


def _fact(fact_id: str, claim: str, cues: tuple[str, ...] = ()) -> Fact:
    return Fact(id=fact_id, claim=claim, cues=cues)


def test_the_same_sentence_under_another_id_is_caught():
    stored = _fact("staging-ssh-port", "Staging SSH is port 2222.")
    assert find_duplicate("Staging SSH is port 2222.", [stored]) is stored


def test_punctuation_and_a_dropped_filler_word_are_not_a_difference():
    stored = _fact("staging-ssh-port", "Staging SSH is port 2222")
    assert find_duplicate("Staging SSH is the port 2222.", [stored]) is stored


def test_a_reversed_relationship_is_a_different_claim():
    """The same three words in another order say the opposite thing."""
    stored = _fact("alice-approves-bob", "Alice approves Bob.")
    assert find_duplicate("Bob approves Alice.", [stored]) is None


def test_two_facts_about_one_name_are_not_one_fact():
    """A shared cue is a shared subject. The words are what makes it one belief."""
    stored = _fact("alice-location", "Alice lives in Paris.", ("alice",))
    assert find_duplicate("Alice works in Paris.", [stored]) is None


def test_one_changed_word_in_a_long_sentence_is_a_different_claim():
    stored = _fact("ssh-port", "Staging SSH is port 2222 on the alpha box")
    assert find_duplicate("Staging SSH is port 2222 on the beta box", [stored]) is None


def test_a_relational_word_is_not_filler():
    """`works with Bob` and `works for Bob` are two claims, not one."""
    stored = _fact("alice-works-with-bob", "Alice works with Bob.")
    assert find_duplicate("Alice works for Bob.", [stored]) is None


def test_a_negated_claim_is_not_called_a_duplicate():
    """Telling a contradiction from a different claim needs meaning; a wrong
    refusal blocks a belief, so the negation is left to the writer."""
    stored = _fact("coffee-choice", "Go's coffee is tubruk")
    assert find_duplicate("Go's coffee is not tubruk", [stored]) is None


def test_an_empty_store_names_nothing():
    assert find_duplicate("Staging SSH is port 2222.", []) is None
