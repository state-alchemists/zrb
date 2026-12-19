from zrb.llm.capabilities.tool_call.override_registry import (
    pop_override_note,
    record_override,
    remove_override,
)


def test_pop_override_note_returns_none_when_nothing_recorded():
    assert pop_override_note("unknown-call-id") is None


def test_pop_override_note_describes_changed_args():
    record_override(
        "call-1", {"path": "a.txt", "content": "x"}, {"path": "b.txt", "content": "x"}
    )

    note = pop_override_note("call-1")

    assert note is not None
    assert "[SYSTEM NOTE]" in note
    assert "path" in note
    assert "b.txt" in note
    # Unchanged args are not restated.
    assert "content" not in note


def test_pop_override_note_is_one_shot():
    record_override("call-2", {"path": "a.txt"}, {"path": "b.txt"})

    assert pop_override_note("call-2") is not None
    assert pop_override_note("call-2") is None


def test_pop_override_note_returns_none_when_args_are_identical():
    record_override("call-3", {"path": "a.txt"}, {"path": "a.txt"})

    assert pop_override_note("call-3") is None


def test_pop_override_note_truncates_long_values():
    record_override("call-4", {"content": "x"}, {"content": "y" * 500})

    note = pop_override_note("call-4")

    assert note is not None
    assert len(note) < 500


def test_remove_override_removes_entry_without_returning_a_note():
    record_override("call-5", {"path": "a.txt"}, {"path": "b.txt"})

    remove_override("call-5")

    assert pop_override_note("call-5") is None


def test_remove_override_is_a_noop_for_unknown_id():
    remove_override("never-recorded")  # must not raise


def test_record_override_keeps_only_the_newest_entries():
    from zrb.llm.capabilities.tool_call.override_registry import MAX_PENDING_OVERRIDES

    total = MAX_PENDING_OVERRIDES + 5
    for index in range(total):
        record_override(f"cap-{index}", {"path": "a"}, {"path": "b"})

    # The oldest strays go first; the newest call still gets its note.
    assert pop_override_note("cap-0") is None
    assert pop_override_note(f"cap-{total - 1}") is not None
    for index in range(total):
        remove_override(f"cap-{index}")
