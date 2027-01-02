"""Ctrl+End puts the reader back on the newest output."""

from unittest.mock import MagicMock

import pytest
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.lexers import SimpleLexer

from zrb.llm.presentation.ui.default.app.follow import OutputFollow, is_at_last_line
from zrb.llm.presentation.ui.default.app.layout import create_output_field
from zrb.llm.presentation.ui.default.keybindings import UIKeybindings


class MockUI:
    """Stand-in UI composing the real `UIKeybindings`, with a real transcript."""

    display = input = tools = property(lambda self: self)

    def __init__(self):
        self.background_tasks = set()
        self.is_thinking = False
        self.output_follow = OutputFollow()
        self.output_field = create_output_field(
            "\n".join(f"L{i}" for i in range(10)),
            SimpleLexer(),
            follow=self.output_follow,
        )
        self.input_field = MagicMock()
        self._keybindings = UIKeybindings(self)

    def setup_app_keybindings(self, app_keybindings, llm_task):
        return self._keybindings.setup_app_keybindings(app_keybindings, llm_task)


@pytest.fixture
def mock_ui():
    return MockUI()


@pytest.fixture
def setup_bindings(mock_ui):
    key_bindings = KeyBindings()
    mock_ui.setup_app_keybindings(key_bindings, MagicMock())
    return key_bindings


def test_ctrl_end_is_bound(setup_bindings):
    assert setup_bindings.get_bindings_for_keys(("c-end",))


def _binding(setup_bindings):
    return setup_bindings.get_bindings_for_keys(("c-end",))[-1]


def test_ctrl_end_jumps_to_the_newest_output(mock_ui, setup_bindings):
    mock_ui.output_field.buffer.cursor_position = 0
    mock_ui.output_follow.record_append(was_at_tail=False)

    assert _binding(setup_bindings).filter()
    _binding(setup_bindings).handler(MagicMock())

    assert is_at_last_line(mock_ui.output_field)
    assert mock_ui.output_follow.following
    assert not mock_ui.output_follow.unseen


def test_ctrl_end_is_left_to_the_input_while_no_pill_is_showing(
    mock_ui, setup_bindings
):
    # Nothing unseen: Ctrl+End is the input's own "end of the draft".
    assert not _binding(setup_bindings).filter()

    # Unseen output, but the reader is already on the last line.
    mock_ui.output_follow.record_append(was_at_tail=False)
    assert not _binding(setup_bindings).filter()
