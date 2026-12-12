"""Verify chat TUI layout construction."""

from dataclasses import fields
from unittest.mock import MagicMock

from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import ConditionalContainer, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.lexers import SimpleLexer
from prompt_toolkit.widgets import TextArea

from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.presentation.ui.default.app.completion import InputCompleter
from zrb.llm.presentation.ui.default.app.layout import (
    create_input_field,
    create_layout,
    create_output_field,
)


def _config(**overrides) -> UIConfig:
    """A `UIConfig` with every slash-command list empty except the ones named.

    `UIConfig`'s command fields default from `CFG.LLM_UI_COMMAND_*`, so
    building one plainly would give a test the full shipped alias set. This
    scopes each test to the commands it names.
    """
    empty = {f.name: [] for f in fields(UIConfig) if f.name.endswith("_commands")}
    return UIConfig(**{**empty, **overrides})


def _history_manager():
    return MagicMock(spec=AnyHistoryManager)


class _FakeSelection:
    """Stand-in `UISelection`: exposes the methods `create_input_field` needs."""

    def __init__(self, active=False):
        self.active = active
        self.move_choice_cursor = MagicMock()

    def has_active_choice(self):
        return self.active


class TestCreateInputField:
    def test_returns_a_multiline_text_area_with_an_input_completer(self):
        field = create_input_field(
            history_manager=_history_manager(),
            ui_config=_config(
                attach_commands=["/attach"],
                exit_commands=["/exit"],
                info_commands=["/info"],
                save_commands=["/save"],
                load_commands=["/load"],
            ),
        )
        assert isinstance(field, TextArea)
        assert field.buffer.multiline()
        assert isinstance(field.completer, InputCompleter)

    def test_up_at_first_line_moves_history_backward_by_default(self):
        field = create_input_field(
            history_manager=_history_manager(),
            ui_config=_config(
                attach_commands=[],
                exit_commands=[],
                info_commands=[],
                save_commands=[],
                load_commands=[],
            ),
        )
        event = MagicMock()
        event.current_buffer.history_backward = MagicMock()
        handler = _handler_bound_to(Keys.Up, field)
        handler(event)
        event.current_buffer.history_backward.assert_called_once_with()

    def test_up_arrow_handler_overrides_history_when_it_consumes_the_key(self):
        up_arrow_handler = MagicMock(return_value=True)
        field = create_input_field(
            history_manager=_history_manager(),
            ui_config=_config(
                attach_commands=[],
                exit_commands=[],
                info_commands=[],
                save_commands=[],
                load_commands=[],
            ),
            up_arrow_handler=up_arrow_handler,
        )
        event = MagicMock()
        event.current_buffer.history_backward = MagicMock()
        handler = _handler_bound_to(Keys.Up, field)
        handler(event)
        up_arrow_handler.assert_called_once_with(event)
        event.current_buffer.history_backward.assert_not_called()

    def test_up_arrow_handler_falls_through_to_history_when_it_declines(self):
        up_arrow_handler = MagicMock(return_value=False)
        field = create_input_field(
            history_manager=_history_manager(),
            ui_config=_config(
                attach_commands=[],
                exit_commands=[],
                info_commands=[],
                save_commands=[],
                load_commands=[],
            ),
            up_arrow_handler=up_arrow_handler,
        )
        event = MagicMock()
        event.current_buffer.history_backward = MagicMock()
        handler = _handler_bound_to(Keys.Up, field)
        handler(event)
        up_arrow_handler.assert_called_once_with(event)
        event.current_buffer.history_backward.assert_called_once_with()

    def test_down_at_last_line_moves_history_forward_by_default(self):
        field = create_input_field(
            history_manager=_history_manager(),
            ui_config=_config(
                attach_commands=[],
                exit_commands=[],
                info_commands=[],
                save_commands=[],
                load_commands=[],
            ),
        )
        event = MagicMock()
        event.current_buffer.history_forward = MagicMock()
        handler = _handler_bound_to(Keys.Down, field)
        handler(event)
        event.current_buffer.history_forward.assert_called_once_with()

    def test_down_arrow_handler_overrides_history_when_it_consumes_the_key(self):
        down_arrow_handler = MagicMock(return_value=True)
        field = create_input_field(
            history_manager=_history_manager(),
            ui_config=_config(
                attach_commands=[],
                exit_commands=[],
                info_commands=[],
                save_commands=[],
                load_commands=[],
            ),
            down_arrow_handler=down_arrow_handler,
        )
        event = MagicMock()
        event.current_buffer.history_forward = MagicMock()
        handler = _handler_bound_to(Keys.Down, field)
        handler(event)
        down_arrow_handler.assert_called_once_with(event)
        event.current_buffer.history_forward.assert_not_called()

    def test_completer_is_wired_with_the_given_commands(self):
        field = create_input_field(
            history_manager=_history_manager(),
            ui_config=_config(
                attach_commands=["/attach"],
                exit_commands=["/exit"],
                info_commands=["/info"],
                save_commands=["/save"],
                load_commands=["/load"],
            ),
        )
        # Exercise the completer through its real public API rather than its
        # private command-list attributes.
        completions = list(
            field.completer.get_completions(
                Document("/exi"), CompleteEvent(completion_requested=True)
            )
        )
        assert any(c.text == "/exit" for c in completions)

    def test_input_is_read_only_and_not_click_focusable_while_choice_is_active(self):
        selection = _FakeSelection(active=False)
        field = _plain_field(choice=selection)

        assert not field.buffer.read_only()
        assert field.control.focus_on_click()
        selection.active = True
        assert field.buffer.read_only()
        assert not field.control.focus_on_click()

    def test_choice_navigation_binding_wins_while_choice_is_active(self):
        selection = _FakeSelection(active=True)
        field = _plain_field(choice=selection)
        event = MagicMock()

        up_bindings = [
            binding
            for binding in field.control.key_bindings.bindings
            if binding.keys == (Keys.Up,)
        ]
        down_bindings = [
            binding
            for binding in field.control.key_bindings.bindings
            if binding.keys == (Keys.Down,)
        ]
        up_bindings[-1].handler(event)
        down_bindings[-1].handler(event)

        assert selection.move_choice_cursor.call_args_list[0].args == (-1,)
        assert selection.move_choice_cursor.call_args_list[1].args == (1,)
        assert up_bindings[-1].filter()

    def test_up_binding_is_disabled_while_choice_is_active(self):
        field = _plain_field(choice=_FakeSelection(active=True))

        bindings = [
            binding
            for binding in field.control.key_bindings.bindings
            if binding.keys == (Keys.Up,)
        ]
        assert len(bindings) == 2
        assert not bindings[0].filter()
        assert bindings[1].filter()

    def test_up_binding_is_active_at_first_line(self):
        field = _plain_field()
        field.text = "line1\nline2\nline3"
        field.buffer.cursor_position = 0
        assert _filter_bound_to(Keys.Up, field)()

    def test_up_binding_is_inactive_off_first_line_with_no_recall(self):
        field = _plain_field()
        field.text = "line1\nline2\nline3"
        field.buffer.cursor_position = len("line1\n") + 2
        assert not _filter_bound_to(Keys.Up, field)()

    def test_up_binding_stays_active_off_first_line_while_recall_is_active(self):
        recall = {"active": False}
        field = _plain_field(recall_active=lambda: recall["active"])
        field.text = "line1\nline2\nline3"
        field.buffer.cursor_position = len("line1\n") + 2
        assert not _filter_bound_to(Keys.Up, field)()
        recall["active"] = True
        assert _filter_bound_to(Keys.Up, field)()

    def test_down_binding_is_active_at_last_line(self):
        field = _plain_field()
        field.text = "line1\nline2\nline3"
        field.buffer.cursor_position = len(field.text)
        assert _filter_bound_to(Keys.Down, field)()

    def test_down_binding_is_inactive_off_last_line(self):
        field = _plain_field()
        field.text = "line1\nline2\nline3"
        field.buffer.cursor_position = 0
        assert not _filter_bound_to(Keys.Down, field)()

    def test_preferred_height_is_one_line_for_a_single_short_line(self):
        field = _plain_field()
        field.text = "one line"
        assert (
            field.preferred_height(
                width=80, max_available_height=20, wrap_lines=True, get_line_prefix=None
            )
            == 1
        )

    def test_preferred_height_counts_explicit_newlines(self):
        field = _plain_field()
        field.text = "a\nb\nc"
        assert (
            field.preferred_height(
                width=80, max_available_height=20, wrap_lines=True, get_line_prefix=None
            )
            == 3
        )

    def test_preferred_height_estimates_wrapped_lines_when_narrow(self):
        field = _plain_field()
        field.text = "x" * 100
        assert (
            field.preferred_height(
                width=10, max_available_height=20, wrap_lines=True, get_line_prefix=None
            )
            == 10
        )

    def test_preferred_height_is_capped_at_ten(self):
        field = _plain_field()
        field.text = "\n".join("line" for _ in range(20))
        assert (
            field.preferred_height(
                width=80, max_available_height=20, wrap_lines=True, get_line_prefix=None
            )
            == 10
        )


def _plain_field(**kwargs):
    return create_input_field(
        history_manager=_history_manager(),
        ui_config=_config(
            attach_commands=[],
            exit_commands=[],
            info_commands=[],
            save_commands=[],
            load_commands=[],
        ),
        **kwargs,
    )


def _filter_bound_to(key, text_area: TextArea):
    kb = text_area.control.key_bindings
    assert kb is not None
    for binding in kb.bindings:
        if binding.keys == (key,):
            return binding.filter
    raise AssertionError(f"no binding for {key!r}")


def _handler_bound_to(key, text_area: TextArea):
    """Find the handler bound to `key` (a prompt_toolkit Keys member) on a
    TextArea built by create_input_field."""
    kb = text_area.control.key_bindings
    assert kb is not None
    for binding in kb.bindings:
        if binding.keys == (key,):
            return binding.handler
    raise AssertionError(f"no binding for {key!r}")


class TestCreateLayout:
    def _fields(self):
        input_field = TextArea()
        output_field = create_output_field("hi", SimpleLexer())
        return input_field, output_field

    def test_returns_a_layout_focused_on_the_input_field(self):
        input_field, output_field = self._fields()
        layout = create_layout(
            "title", "jargon", input_field, output_field, lambda: "i", lambda: "s"
        )
        assert isinstance(layout, Layout)
        assert layout.current_window is input_field.window

    def test_output_field_is_part_of_the_layout(self):
        input_field, output_field = self._fields()
        layout = create_layout(
            "title", "jargon", input_field, output_field, lambda: "i", lambda: "s"
        )
        assert output_field.window in list(layout.find_all_windows())

    def test_the_completions_menu_is_the_layouts_only_float(self):
        """A float covers the transcript, and the pane under it cannot be read
        or scrolled while the float holds the focus, so no panel floats."""
        input_field, output_field = self._fields()
        layout = create_layout(
            "title", "jargon", input_field, output_field, lambda: "i", lambda: "s"
        )
        floats = layout.container.floats
        assert len(floats) == 1
        assert isinstance(floats[0].content, CompletionsMenu)

    def test_no_agent_activity_panel_when_not_given(self):
        input_field, output_field = self._fields()
        layout = create_layout(
            "title", "jargon", input_field, output_field, lambda: "i", lambda: "s"
        )
        without_children = layout.container.content.children

        layout_with = create_layout(
            "title",
            "jargon",
            input_field,
            output_field,
            lambda: "i",
            lambda: "s",
            agent_activity_text=lambda: "active",
        )
        with_children = layout_with.container.content.children
        assert len(with_children) == len(without_children) + 1

    def test_agent_activity_panel_renders_the_given_callable(self):
        input_field, output_field = self._fields()

        def activity_text():
            return "1 sub-agent running"

        layout = create_layout(
            "title",
            "jargon",
            input_field,
            output_field,
            lambda: "i",
            lambda: "s",
            agent_activity_text=activity_text,
        )
        panel = [
            child
            for child in layout.container.content.children
            if isinstance(child, ConditionalContainer)
            and isinstance(child.content, Window)
            and isinstance(child.content.content, FormattedTextControl)
            and child.content.content.text is activity_text
        ]
        assert len(panel) == 1

    def test_the_badge_line_keeps_its_row_while_nothing_is_shown(self):
        """The row is always there, blank when no feature has a badge.

        It sits above the status bar and below the input, so a row that opens
        and closes takes a line off the transcript every time a feature or a
        hook starts and gives it back when it stops: the pane shifts under the
        reader twice a turn, which is the flicker this reserves against.
        """
        input_field, output_field = self._fields()
        badges: list = []

        def badge_text():
            return badges

        def status_text():
            return "s"

        layout = create_layout(
            "title",
            "jargon",
            input_field,
            output_field,
            lambda: "i",
            status_text,
            badge_bar_text=badge_text,
        )
        children = layout.container.content.children
        badge_line, status_bar = children[-2], children[-1]
        assert not isinstance(badge_line, ConditionalContainer)
        assert isinstance(badge_line, Window)
        assert badge_line.height == 1
        assert badge_line.content.text is badge_text
        assert status_bar.content.text is status_text
        assert badge_line.content.text() == []
        badges.append(("", " 🎤 listening "))
        assert badge_line.content.text() == [("", " 🎤 listening ")]

    def test_the_info_bar_window_is_as_tall_as_the_bar(self):
        """The window is as tall as the bar, so every row added to it shows.

        `Dir:` and `Git:` are the rows that would be cut off if the bar drew
        four rows and the window reserved three.
        """
        input_field, output_field = self._fields()
        bar = "one\ntwo\nthree\nfour"
        layout = create_layout(
            "title", "jargon", input_field, output_field, lambda: bar, lambda: "s"
        )
        info_bar = [
            window
            for window in _windows(layout.container)
            if window.style == "class:info-bar"
        ]
        assert len(info_bar) == 1
        assert info_bar[0].height == 4


def _windows(container):
    """Every `Window` under a container, in tree order."""
    if isinstance(container, Window):
        yield container
    for child in container.get_children():
        yield from _windows(child)
