"""The core as a window: pins reserved, loops rotating, nothing lost in silence."""

from zrb.llm.contracts.memory.model import KIND_LOOP, Fact
from zrb.llm.contracts.memory.render import (
    block_budget,
    core_line,
    is_core_fact,
    render_core_view,
    render_widest_core,
    render_window_note,
)

NOW = "2026-12-01T00:00:00"
TODAY = "2026-12-29"


def _pin(fact_id: str) -> Fact:
    return Fact(id=fact_id, claim=f"Claim {fact_id}.", pin=True, updated=NOW)


def _loop(fact_id: str, updated: str = NOW) -> Fact:
    return Fact(id=fact_id, claim=f"Thread {fact_id}.", kind=KIND_LOOP, updated=updated)


def test_a_busy_loop_list_never_pushes_a_pin_out_of_the_block():
    """Pins are the tier that is reserved; loops are the tier that gives way."""
    facts = [_pin("belief"), *(_loop(f"loop-{index}") for index in range(20))]

    view = render_core_view(facts, cap=200, today=TODAY)

    assert "[belief]" in view.text
    assert [fact.id for fact in view.pins] == ["belief"]
    assert view.pins_cut == 0
    assert view.hidden


def test_the_windows_together_cover_every_loop():
    """Rotation is a ring, not a sample: no loop is permanently out of sight."""
    loops = [_loop(f"loop-{index}") for index in range(9)]
    seen: set[str] = set()
    offset = 0
    for _ in range(2 * len(loops)):
        view = render_core_view(loops, cap=120, today=TODAY, offset=offset)
        seen.update(fact.id for fact in view.shown)
        assert view.shown, "a window that shows nothing cannot advance the cursor"
        offset = (offset + len(view.shown)) % len(loops)
        if not view.hidden:
            break

    assert seen == {fact.id for fact in loops}


def test_the_note_names_what_the_window_left_out():
    """A count alone says something is missing and nothing about what."""
    loops = [_loop(f"loop-{index}") for index in range(12)]

    view = render_core_view(loops, cap=100, today=TODAY)
    note = render_window_note(view)

    assert "Open loops rotate" in note
    assert view.hidden[0].id in note
    assert "more" in note


def test_a_window_that_hides_nothing_says_nothing():
    view = render_core_view([_loop("only-one")], cap=1000, today=TODAY)

    assert view.hidden == ()
    assert render_window_note(view) == ""


def test_a_pin_tier_over_the_cap_is_still_cut_and_counted():
    """The reservation is against loops; the cap stays the outer bound."""
    facts = [_pin(f"belief-{index}") for index in range(10)]

    view = render_core_view(facts, cap=60, today=TODAY)

    assert len(view.text) <= 60
    assert view.pins_cut > 0
    assert block_budget(view).cut == view.pins_cut


def test_an_oversized_loop_does_not_hide_the_short_ones_behind_it():
    """One long thread must not end the window; it is skipped and named."""
    long_claim = "word " * 60
    facts = [
        _loop("huge"),
        Fact(id="short", claim="Short.", kind=KIND_LOOP, updated=NOW),
    ]
    facts[0] = Fact(id="huge", claim=long_claim.strip(), kind=KIND_LOOP, updated=NOW)

    view = render_core_view(facts, cap=120, today=TODAY)

    assert [fact.id for fact in view.shown] == ["short"]
    assert [fact.id for fact in view.hidden] == ["huge"]
    assert "huge" in render_window_note(view)


def test_the_window_is_a_ring():
    """An offset past the end wraps rather than empty: the cursor is modulo."""
    facts = [_loop(f"loop-{index}") for index in range(3)]

    start = render_core_view(facts, cap=60, today=TODAY, offset=0)
    wrapped = render_core_view(facts, cap=60, today=TODAY, offset=3)

    assert start.text == wrapped.text


def test_the_loop_heading_is_charged_to_the_cap():
    """The section's heading is characters the block spends, not free space.

    A line that fits the room but not the heading rendered past the cap: at 70
    characters a 68-character loop line became an 82-character block.
    """
    loop = _loop("only-loop")
    line = core_line(loop, TODAY)
    assert line is not None
    cap = len(line) + 2  # the line and the separator between two sections

    cramped = render_core_view([loop], cap=cap, today=TODAY)

    assert len(cramped.text) <= cap
    assert cramped.text == ""
    assert [fact.id for fact in cramped.hidden] == ["only-loop"]
    # And with the heading paid for, the same loop does render.
    roomy = render_core_view([loop], cap=cap + len("## Open loops") + 1, today=TODAY)
    assert [fact.id for fact in roomy.shown] == ["only-loop"]
    assert roomy.text == f"## Open loops\n{line}"


def test_core_view_shown_ids_matches_delivered_pins_loops_and_scheduled():
    """`shown_ids` names every claim the capped view kept and nothing it hid."""
    facts = [
        _pin("pin-a"),
        _loop("loop-a"),
        _loop("loop-b"),
        Fact(
            id="tue-sched",
            claim="Tuesday check.",
            when=("tue",),
            updated=NOW,
        ),
        Fact(
            id="wed-sched",
            claim="Wednesday check.",
            when=("wed",),
            updated=NOW,
        ),
    ]
    # 2026-12-29 is Tuesday: pin-a, loop-a, loop-b and tue-sched fit a roomy cap.
    full = render_core_view(facts, cap=1000, today=TODAY)
    assert full.shown_ids == ("pin-a", "loop-b", "loop-a", "tue-sched")
    assert "wed-sched" not in full.shown_ids

    # Tight cap keeps pin-a and drops loops/scheduled from shown_ids.
    tight = render_core_view(facts, cap=40, today=TODAY)
    assert tight.shown_ids == tuple(
        f.id for f in (*tight.pins, *tight.shown, *tight.scheduled_shown)
    )
    assert "pin-a" in tight.shown_ids
    assert "tue-sched" not in tight.shown_ids


def test_widest_core_filters_real_expiry_while_reserving_live_loop_age():
    """`render_widest_core` respects `until` on `as_of_day` without a sentinel date."""
    expired_loop = Fact(
        id="expired-loop",
        claim="Old thread.",
        kind=KIND_LOOP,
        until="2026-12-20",
        updated=NOW,
    )
    live_loop = Fact(
        id="live-loop",
        claim="Active thread.",
        kind=KIND_LOOP,
        until="2027-06-01",
        updated=NOW,
    )
    plain = Fact(id="plain", claim="Unpinned.", updated=NOW)

    widest = render_widest_core([expired_loop, live_loop, plain], as_of_day=TODAY)

    assert "expired-loop" not in widest
    assert "live-loop" in widest
    assert " · " in widest
    assert not is_core_fact(expired_loop, TODAY)
    assert is_core_fact(live_loop, TODAY)
    assert not is_core_fact(plain, TODAY)
