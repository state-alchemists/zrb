"""What the engine presents, and what it leaves alone.

`_present_answer` runs before the Stop hooks, so its rules are about the two
cases that must not draw: a nested run, whose answer belongs to the tool that
delegated it, and a turn with no text to draw.
"""

from types import SimpleNamespace

import pytest

from zrb.llm.contracts.shared.agent_state import current_answer_presenter
from zrb.llm.engine.agent.run.completion import _present_answer
from zrb.llm.engine.agent.run.session_extension import ExtensionState


@pytest.fixture
def presented():
    answers: list[str] = []
    token = current_answer_presenter.set(answers.append)
    yield answers
    current_answer_presenter.reset(token)


def test_the_finished_answer_is_presented(presented):
    _present_answer(
        SimpleNamespace(output="Hello, Go."),
        nested_run=False,
        extension_state=ExtensionState(),
    )

    assert presented == ["Hello, Go."]


def test_a_nested_run_presents_nothing(presented):
    """A sub-agent's answer is the delegating tool's to draw, not the
    surface's — the parent turn is still running."""
    _present_answer(
        SimpleNamespace(output="Hello, Go."),
        nested_run=True,
        extension_state=ExtensionState(),
    )

    assert presented == []


def test_a_deferred_output_presents_nothing(presented):
    """A turn that answered with tool requests has no text to show."""
    _present_answer(
        SimpleNamespace(output=object()),
        nested_run=False,
        extension_state=ExtensionState(),
    )

    assert presented == []


def test_a_blank_answer_presents_nothing(presented):
    _present_answer(
        SimpleNamespace(output=" \n "),
        nested_run=False,
        extension_state=ExtensionState(),
    )

    assert presented == []


def test_a_side_effect_continuation_presents_nothing(presented):
    """A non-replacing extension returns the earlier answer, not this round's
    acknowledgement."""
    state = ExtensionState(extended=True, return_extended=False, answer_captured=True)

    _present_answer(
        SimpleNamespace(output="Side-effect acknowledgment"),
        nested_run=False,
        extension_state=state,
    )

    assert presented == []


def test_a_replacement_continuation_is_presented(presented):
    """A blocking or replacing extension returns this round's answer."""
    state = ExtensionState(extended=True, return_extended=True, answer_captured=False)

    _present_answer(
        SimpleNamespace(output="The replacement"),
        nested_run=False,
        extension_state=state,
    )

    assert presented == ["The replacement"]
