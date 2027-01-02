"""The prompt_toolkit containers the default UI's screen is made of.

`create_input_field`, `create_output_field` and `create_layout` build the input
frame, the transcript and the HSplit around them; every panel but the completion
menu docks into it rather than floating over the transcript. What the bars say is
painted in `output_chrome.py`, from text the UI supplies.
"""

from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any, cast

from prompt_toolkit.application import get_app
from prompt_toolkit.filters import Condition, Filter, has_completions, has_selection
from prompt_toolkit.formatted_text import HTML, AnyFormattedText, to_formatted_text
from prompt_toolkit.history import History
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import HSplit, Layout, Window, WindowAlign
from prompt_toolkit.layout.containers import (
    AnyContainer,
    ConditionalContainer,
    Float,
    FloatContainer,
)
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.lexers import Lexer
from prompt_toolkit.mouse_events import MouseEventType
from prompt_toolkit.utils import Event
from prompt_toolkit.widgets import Frame, TextArea

from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.presentation.ui.default.app.completion import InputCompleter
from zrb.llm.presentation.ui.default.app.keybinding import (
    bind_choice_navigation,
    create_output_keybindings,
)
from zrb.llm.presentation.ui.default.app.lexer import apply_style_escape_mapping

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.default.app.follow import OutputFollow
    from zrb.llm.presentation.ui.default.selection import UISelection

_NEW_OUTPUT_PILL_TEXT = " ↓ New output · Ctrl+End or click to jump "
INPUT_FRAME_TITLE = "Ctrl+J newline · Ctrl+E edit · Ctrl+V/Alt+V paste · ESC cancel"


def create_input_field(
    history_manager: AnyHistoryManager,
    ui_config: UIConfig,
    custom_commands: list[AnyCustomCommand] | None = None,
    history: History | None = None,
    custom_model_names: list[str] | None = None,
    up_arrow_handler: Callable[[Any], bool] | None = None,
    down_arrow_handler: Callable[[Any], bool] | None = None,
    recall_active: Callable[[], bool] | None = None,
    choice: "UISelection | None" = None,
    edit_in_editor: Callable[[KeyPressEvent], Awaitable[None]] | None = None,
) -> TextArea:
    @Condition
    def is_choice_active() -> bool:
        return choice is not None and choice.has_active_choice()

    text_area = _DynamicHeightTextArea(
        multiline=True,
        wrap_lines=True,
        history=history,
        completer=InputCompleter(
            history_manager=history_manager,
            ui_config=ui_config,
            custom_commands=custom_commands,
            custom_model_names=custom_model_names,
        ),
        complete_while_typing=True,
        focus_on_click=~is_choice_active,
        read_only=is_choice_active,
        style="class:input_field",
        dont_extend_height=True,
    )
    _bind_input_keybindings(
        text_area,
        is_choice_active=is_choice_active,
        up_arrow_handler=up_arrow_handler,
        down_arrow_handler=down_arrow_handler,
        recall_active=recall_active,
        choice=choice,
        edit_in_editor=edit_in_editor,
    )
    return text_area


def create_output_field(
    greeting: str,
    lexer: Lexer,
    key_bindings: KeyBindings | None = None,
    input_field: "TextArea | None" = None,
    choice: "UISelection | None" = None,
    follow: "OutputFollow | None" = None,
) -> TextArea:
    def get_line_prefix(line_number: int, wrap_number: int) -> AnyFormattedText:
        return " "

    # An empty greeting adds no padding: the default UI appends its own panel.
    initial_text = greeting.rstrip() + "\n\n" if greeting.strip() != "" else ""
    text_area = TextArea(
        text=initial_text,
        read_only=True,
        scrollbar=False,
        wrap_lines=True,
        lexer=lexer,
        focus_on_click=True,
        focusable=True,
        get_line_prefix=get_line_prefix,
        style="class:output_field",
        dont_extend_height=False,
    )
    # The transcript holds raw ANSI escapes `CLIStyleLexer` does not paint.
    apply_style_escape_mapping(text_area)
    if key_bindings is None and input_field is not None:
        # PageUp/PageDown scroll this pane whichever pane has the focus, so it
        # is handed over rather than left to the focused one.
        key_bindings = create_output_keybindings(
            input_field, choice, output_field=text_area, follow=follow
        )
    if key_bindings is not None:
        text_area.control.key_bindings = key_bindings

    _bind_scroll_to_cursor(text_area, follow=follow)
    # The transcript repaints through `UIOutput.schedule_invalidate`, which
    # coalesces a stream's chunks; the buffer must not repaint per chunk ahead
    # of that. Keys and the mouse still repaint after being handled.
    text_area.control.get_invalidate_events = _no_invalidate_events

    text_area.buffer.cursor_position = len(text_area.text)
    return text_area


def create_layout(
    title: str,
    jargon: str,
    input_field: TextArea,
    output_field: TextArea,
    info_bar_text: Callable[[], AnyFormattedText],
    status_bar_text: Callable[[], AnyFormattedText],
    agent_activity_text: Callable[[], AnyFormattedText] | None = None,
    badge_bar_text: Callable[[], AnyFormattedText] | None = None,
    queued_messages_text: Callable[[], AnyFormattedText] | None = None,
    dock_panels: list[AnyContainer] | None = None,
    input_panel: AnyContainer | None = None,
    input_panel_active: Filter | None = None,
    follow: "OutputFollow | None" = None,
) -> Layout:
    rows = [
        _create_title_bar(title, jargon),
        Window(
            height=_info_bar_height(info_bar_text),
            content=FormattedTextControl(info_bar_text),
            style="class:info-bar",
        ),
        Window(height=1),
        output_field,
        _build_new_output_pill(output_field, follow),
        *_build_queued_panel(queued_messages_text),
        *(dock_panels or []),
        *_input_slot(input_field, input_panel, input_panel_active),
        _create_help_hint(),
        *_build_bottom_panels(agent_activity_text, badge_bar_text),
        Window(
            height=2,
            content=FormattedTextControl(status_bar_text),
            style="class:bottom-toolbar",
        ),
    ]
    completion_menu = Float(
        xcursor=True,
        ycursor=True,
        content=CompletionsMenu(max_height=16, scroll_offset=1),
    )
    return Layout(
        FloatContainer(content=HSplit(rows), floats=[completion_menu]),
        focused_element=input_field,
    )


def _create_title_bar(title: str, jargon: str) -> Window:
    title_text = HTML(" <title-text><b> {} </b></title-text> <faint>| {}</faint>")
    return Window(
        height=2,
        content=FormattedTextControl(title_text.format(title, jargon)),
        style="class:title-bar",
        align=WindowAlign.CENTER,
    )


def _create_help_hint() -> Window:
    return Window(
        height=1,
        content=FormattedTextControl(
            HTML("<faint> Ctrl+O expand/collapse · /help</faint>")
        ),
        align=WindowAlign.CENTER,
    )


class _DynamicHeightTextArea(TextArea):
    def __init__(self, *args, **kwargs):
        kwargs.pop("height", None)
        super().__init__(*args, **kwargs)

    def preferred_height(
        self,
        width: int,
        max_available_height: int,
        wrap_lines: bool,
        get_line_prefix,
    ) -> int:
        text = self.text
        line_count = text.count("\n") + 1
        if wrap_lines and width > 0:
            wrapped_lines = sum(
                (len(line) + width - 1) // width if line else 1
                for line in text.split("\n")
            )
            line_count = max(line_count, wrapped_lines)
        return min(max(line_count, 1), 10)


def _bind_input_keybindings(
    text_area: TextArea,
    *,
    is_choice_active: Filter,
    up_arrow_handler: Callable[[KeyPressEvent], bool] | None,
    down_arrow_handler: Callable[[KeyPressEvent], bool] | None,
    recall_active: Callable[[], bool] | None,
    choice: "UISelection | None",
    edit_in_editor: Callable[[KeyPressEvent], Awaitable[None]] | None,
) -> None:
    kb = text_area.control.key_bindings
    if kb is None:
        kb = KeyBindings()
        text_area.control.key_bindings = kb
    kb = cast(KeyBindings, kb)

    @Condition
    def is_first_line() -> bool:
        return text_area.document.cursor_position_row == 0

    @Condition
    def is_last_line() -> bool:
        return (
            text_area.document.cursor_position_row == text_area.document.line_count - 1
        )

    @Condition
    def is_recall_active() -> bool:
        return recall_active is not None and recall_active()

    @kb.add(
        "up",
        filter=(is_first_line | is_recall_active)
        & ~has_selection
        & ~has_completions
        & ~is_choice_active,
    )
    def _(event):
        if up_arrow_handler is not None and up_arrow_handler(event):
            return
        event.current_buffer.history_backward()

    @kb.add(
        "down",
        filter=is_last_line & ~has_selection & ~has_completions & ~is_choice_active,
    )
    def _(event):
        if down_arrow_handler is not None and down_arrow_handler(event):
            return
        event.current_buffer.history_forward()

    @kb.add("c-e", filter=~is_choice_active & ~has_completions)
    async def _(event):
        if edit_in_editor is not None:
            await edit_in_editor(event)

    bind_choice_navigation(kb, choice, is_choice_active)


def _bind_scroll_to_cursor(
    text_area: TextArea, lines: int = 3, follow: "OutputFollow | None" = None
) -> None:
    """Make the mouse wheel move the output cursor instead of the viewport.

    The window pins itself to the cursor, so nudging `vertical_scroll` would
    snap back on the next streamed chunk. Moving the cursor scrolls for real
    and, leaving the last line, pauses auto-follow. Works whichever pane has
    focus.

    *follow*, when one is given, is told where the cursor landed: the refresh
    loop repaints after the text has grown and cannot work out for itself
    whether the reader is following or reading further up.
    """
    control = text_area.control
    inner_handler = control.mouse_handler

    def mouse_handler(mouse_event):
        buf = text_area.buffer
        if mouse_event.event_type == MouseEventType.SCROLL_UP:
            buf.cursor_position += buf.document.get_cursor_up_position(count=lines)
            _note_follow(follow, text_area)
            return None
        if mouse_event.event_type == MouseEventType.SCROLL_DOWN:
            buf.cursor_position += buf.document.get_cursor_down_position(count=lines)
            _note_follow(follow, text_area)
            return None
        return inner_handler(mouse_event)

    control.mouse_handler = mouse_handler


def _note_follow(follow: "OutputFollow | None", text_area: TextArea) -> None:
    """Tell *follow* where the pane's cursor is, when anything is listening."""
    if follow is not None:
        follow.note(text_area)


def _no_invalidate_events() -> Iterable[Event[object]]:
    return ()


def _build_new_output_pill(
    output_field: TextArea, follow: "OutputFollow | None"
) -> Window:
    """The row under the transcript: a pill while output waits below the view.

    Always one row, so the transcript does not jump when the pill comes and
    goes. Blank without *follow*, or while the reader is at the tail.
    """
    if follow is None:
        return Window(height=1)

    def jump_to_tail(mouse_event):
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return NotImplemented
        follow.jump_to_tail(output_field)
        get_app().invalidate()
        return None

    def get_text() -> AnyFormattedText:
        if not follow.has_unseen_below(output_field):
            return []
        return [(CFG.LLM_UI_STYLE_STATUS, _NEW_OUTPUT_PILL_TEXT, jump_to_tail)]

    return Window(
        height=1, content=FormattedTextControl(get_text), align=WindowAlign.CENTER
    )


def _build_queued_panel(
    queued_messages_text: Callable[[], AnyFormattedText] | None,
) -> list[AnyContainer]:
    if queued_messages_text is None:
        return []
    return [
        ConditionalContainer(
            Window(
                content=FormattedTextControl(queued_messages_text),
                dont_extend_height=True,
                style="class:bottom-toolbar",
            ),
            filter=Condition(lambda: bool(queued_messages_text())),
        )
    ]


def _build_bottom_panels(
    agent_activity_text: Callable[[], AnyFormattedText] | None,
    badge_bar_text: Callable[[], AnyFormattedText] | None,
) -> list[AnyContainer]:
    panels: list[AnyContainer] = []
    if agent_activity_text is not None:
        panels.append(
            ConditionalContainer(
                Window(
                    content=FormattedTextControl(agent_activity_text),
                    dont_extend_height=True,
                    style="class:bottom-toolbar",
                ),
                filter=Condition(lambda: bool(agent_activity_text())),
            )
        )
    if badge_bar_text is not None:
        panels.append(
            Window(
                height=1,
                content=FormattedTextControl(badge_bar_text),
                style="class:bottom-toolbar",
            )
        )
    return panels


def _info_bar_height(info_bar_text: Callable[[], AnyFormattedText]) -> int:
    """The lines the info bar draws, counted from the text it is handed."""
    fragments = to_formatted_text(info_bar_text())
    return "".join(fragment[1] for fragment in fragments).count("\n") + 1


def _input_slot(
    input_field: TextArea,
    input_panel: AnyContainer | None,
    input_panel_active: Filter | None,
) -> list:
    """The input's row: the input frame, or the panel that stands in its place.

    A panel whose input is dead may stand in the input frame's place; a panel
    that keeps the input alive docks above it. Nothing typed reaches the input
    while such a panel is up, so the frame would be three rows of dead weight.
    """
    input_frame = Frame(input_field, title=INPUT_FRAME_TITLE, style="class:input-frame")
    if input_panel is None or input_panel_active is None:
        return [input_frame]
    return [
        ConditionalContainer(content=input_panel, filter=input_panel_active),
        ConditionalContainer(content=input_frame, filter=~input_panel_active),
    ]
