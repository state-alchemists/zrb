"""The slot a plugin that renders a choice on its own page registers into.

`ui.picker` is a read-only property of the UI serving a run, so a process
cannot replace it without assigning over zrb's UI class. It registers its
`AnyUIPicker` here instead, and `tool/ask.py` asks that one; with nothing
registered, the UI's own picker answers.
"""

import pytest

from zrb.llm.contracts.ui.any_ui_picker import AnyUIPicker, ChoiceSpec
from zrb.llm.contracts.ui.page_picker import (
    get_page_picker,
    page_picker,
    reset_page_picker,
    use_page_picker,
)


class RecordingPicker(AnyUIPicker):
    """A plugin's own picker: answers with the label it was built with."""

    def __init__(self, answer: str) -> None:
        self.answer = answer

    async def ask_user_choice(
        self, spec: ChoiceSpec, agent_id: str | None = None
    ) -> str:
        return self.answer


@pytest.fixture(autouse=True)
def _clear_the_slot():
    """Registration is process-wide, so it is cleared on the way in and out."""
    reset_page_picker()
    try:
        yield
    finally:
        reset_page_picker()


def test_nothing_registered_finds_no_picker():
    assert get_page_picker() is None


def test_a_registered_picker_is_the_one_found():
    picker = RecordingPicker("Postgres")
    use_page_picker(picker)
    assert get_page_picker() is picker


def test_the_slot_holds_a_picker_and_not_a_bare_coroutine_function():
    """What it takes is the contract, so the caller can be typed against it."""
    use_page_picker(RecordingPicker("Postgres"))
    assert isinstance(get_page_picker(), AnyUIPicker)


def test_a_picker_can_be_taken_back():
    use_page_picker(RecordingPicker("Postgres"))
    use_page_picker(None)
    assert get_page_picker() is None


def test_a_reset_leaves_no_picker_behind():
    use_page_picker(RecordingPicker("Postgres"))
    reset_page_picker()
    assert get_page_picker() is None


def test_a_scoped_picker_outranks_the_process_wide_one():
    """A page per run: the run's own page answers, not the last one to register."""
    use_page_picker(RecordingPicker("the process's page"))
    mine = RecordingPicker("this run's page")
    with page_picker(mine):
        assert get_page_picker() is mine


def test_leaving_the_scope_gives_the_previous_picker_back():
    process = RecordingPicker("the process's page")
    use_page_picker(process)
    with page_picker(RecordingPicker("this run's page")):
        pass
    assert get_page_picker() is process


def test_two_scopes_do_not_answer_each_other():
    """The finding this pair of tests answers: one slot, two runs, no leak."""
    first, second = RecordingPicker("first"), RecordingPicker("second")
    with page_picker(first):
        first_saw = get_page_picker()
        with page_picker(second):
            second_saw = get_page_picker()
        first_saw_after = get_page_picker()
    assert first_saw is first
    assert second_saw is second
    assert first_saw_after is first


def test_a_reset_clears_the_scope_too():
    """A reset is the suite's own lever, so it must leave nothing scoped either."""
    with page_picker(RecordingPicker("this run's page")):
        reset_page_picker()
        assert get_page_picker() is None
