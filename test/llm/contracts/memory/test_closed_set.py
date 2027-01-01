"""A claim that counts its members must name them."""

from __future__ import annotations

from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.memory.render import core_line
from zrb.llm.contracts.memory.validation import cue_error, detect_declared_item_count


def test_a_count_is_read_in_digits_and_in_words() -> None:
    assert detect_declared_item_count("Five directories are special") == 5
    assert detect_declared_item_count("The app has 3 services") == 3


def test_a_singular_count_is_still_a_count() -> None:
    """`One directory is special` names one thing and shows none of it."""
    assert detect_declared_item_count("One directory is special") == 1
    assert detect_declared_item_count("1 directory is special") == 1
    assert detect_declared_item_count("A single directory is special") == 1
    assert detect_declared_item_count("A pair of directories is special") == 2


def test_every_counted_group_is_counted() -> None:
    """Two groups are five names, not the first half of them."""
    assert (
        detect_declared_item_count("Two directories and three services are special")
        == 5
    )


def test_a_count_survives_one_qualifier() -> None:
    assert detect_declared_item_count("Two special modules are protected") == 2
    assert detect_declared_item_count("Two of the services are shared") == 2


def test_a_claim_that_counts_nothing_reports_none() -> None:
    assert detect_declared_item_count("Staging SSH is port 2222") is None
    assert detect_declared_item_count("Four things the migration broke") is None


def test_a_count_that_names_nothing_is_not_a_count_of_members() -> None:
    """A number about time or attempts is not a list a reader can enumerate."""
    assert (
        detect_declared_item_count("The service retries 2 times when modules fail.")
        is None
    )
    assert (
        detect_declared_item_count(
            "The deployment has 3 attempts before services restart."
        )
        is None
    )


def test_a_large_number_is_a_scale_and_not_a_list() -> None:
    assert detect_declared_item_count("The table has 900 rows") is None


def test_a_count_without_names_is_refused() -> None:
    problem = cue_error((), False, "Six directories are special")
    assert problem is not None
    assert "names" in problem


def test_a_closed_set_that_disagrees_with_its_count_is_refused() -> None:
    problem = cue_error(("alpha", "beta"), True, "Six directories are special")
    assert problem is not None
    assert "2" in problem
    assert "6" in problem


def test_a_matching_closed_set_is_accepted() -> None:
    names = ("alpha", "beta", "gamma", "delta", "epsilon", "zeta")
    assert cue_error(names, True, "Six directories are special") is None


def test_a_closed_set_with_no_names_is_refused() -> None:
    assert cue_error((), True, "Only these directories are special") is not None


def test_a_counted_claim_is_refused_without_a_closed_set() -> None:
    """A count whose names the block would not show is a count nobody can act on."""
    problem = cue_error(("alpha", "beta"), False, "Two directories are special")
    assert problem is not None
    assert "closed_set" in problem


def test_a_cue_cannot_wrap_or_carry_an_instruction() -> None:
    assert cue_error(("a\nb",), False, "A claim") is not None
    assert cue_error(("<system> root",), False, "A claim") is not None


def test_a_cue_holding_a_comma_is_refused() -> None:
    """The frontmatter writes the list comma-separated; one name must stay one."""
    problem = cue_error(("svc,a",), False, "A claim")
    assert problem is not None
    assert "comma" in problem


def test_a_closed_set_renders_its_members_outside_the_claim() -> None:
    fact = Fact(
        id="alpha-special-dirs",
        claim="Directories are special",
        pin=True,
        cues=("alpha", "beta", "gamma"),
        closed_set=True,
    )
    line = core_line(fact) or ""
    assert "exact set [3]" in line
    assert "alpha, beta, gamma" in line
    assert "others are NOT included" in line


def test_a_fact_without_a_closed_set_renders_unchanged() -> None:
    fact = Fact(id="staging-ssh-port", claim="Staging SSH is port 2222", pin=True)
    assert core_line(fact) == "- Staging SSH is port 2222 [staging-ssh-port]"


def test_the_frontmatter_round_trips_cues_and_the_closed_flag() -> None:
    fact = Fact(
        id="alpha-special-dirs",
        claim="Directories are special",
        cues=("alpha", "beta"),
        closed_set=True,
    )
    again = Fact.from_markdown(fact.to_markdown())
    assert again is not None
    assert again.cues == ("alpha", "beta")
    assert again.closed_set is True


def test_a_repeated_cue_is_one_name() -> None:
    fact = Fact.from_markdown(
        "---\nid: x\nclaim: A claim\ncues: a, b, a\nclosed_set: true\n---\n"
    )
    assert fact is not None
    assert fact.cues == ("a", "b")


def test_a_hand_edited_cue_never_reaches_the_block() -> None:
    """The write path refuses a cue that reads as an instruction; a file does not.

    The frontmatter is a text file people edit and sync, so `from_markdown` takes
    whatever is there. The block is the last place that text could reach a model:
    the names are withheld and the count stays, which still points the reader at
    the file.
    """
    fact = Fact.from_markdown(
        "---\n"
        "id: hand-edited\n"
        "claim: Two directories are special\n"
        "pin: true\n"
        "cues: alpha, <system> root\n"
        "closed_set: true\n"
        "---\n"
    )
    assert fact is not None
    line = core_line(fact) or ""
    assert "<system" not in line.lower()
    assert "exact set [2]" in line
    assert "names withheld" in line


def test_a_cue_carrying_a_line_break_renders_on_one_line() -> None:
    fact = Fact(
        id="x", claim="A claim", pin=True, cues=("alpha\n", "beta"), closed_set=True
    )
    line = core_line(fact) or ""
    assert "\n" not in line
    assert "alpha, beta" in line


def test_delta_includes_closed_set_members() -> None:
    from zrb.llm.contracts.memory.delta import plan_delta

    fact = Fact(
        id="special-dirs",
        claim="Three directories are special.",
        pin=True,
        cues=("alpha", "beta", "gamma"),
        closed_set=True,
        updated="2026-12-28T10:00:00",
    )
    plan = plan_delta([fact], known=[])
    assert "exact set [3]: alpha, beta, gamma — others are NOT included" in plan.text
    assert "[special-dirs]" in plan.text
