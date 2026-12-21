"""Prompt-toolkit Application and docked panel builders for the default terminal UI."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.util.cli.terminal import get_terminal_size

if TYPE_CHECKING:
    from prompt_toolkit import Application
    from prompt_toolkit.filters import Filter
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.layout.containers import AnyContainer
    from prompt_toolkit.styles import Style

    from zrb.llm.presentation.ui.default.agent_picker import UIAgentPicker
    from zrb.llm.presentation.ui.default.app.redirection import GlobalStreamCapture
    from zrb.llm.presentation.ui.default.selection import UISelection
    from zrb.llm.presentation.ui.default.side_question import UISideQuestion
    from zrb.llm.presentation.ui.default.ui import UI

logger = logging.getLogger(__name__)


def create_dock_panels(side_question: UISideQuestion) -> list[AnyContainer]:
    """Panels that dock above the input while active (`/btw`)."""
    # lazy: heavy third-party
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.layout.containers import ConditionalContainer

    return [
        ConditionalContainer(
            side_question.side_question_panel(),
            filter=Condition(side_question.has_rows),
        )
    ]


def create_input_panel(
    selection: UISelection, agent_picker: UIAgentPicker
) -> AnyContainer:
    """Panels that replace the input frame while active (choice and agent picker)."""
    # lazy: heavy third-party
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.layout import HSplit
    from prompt_toolkit.layout.containers import ConditionalContainer

    return HSplit(
        [
            ConditionalContainer(
                selection.choice_panel(),
                filter=Condition(selection.has_active_choice),
            ),
            ConditionalContainer(
                agent_picker.agent_picker_panel(),
                filter=Condition(agent_picker.has_active_agent_picker),
            ),
        ]
    )


def create_input_panel_active_filter(
    ui: UI, selection: UISelection, agent_picker: UIAgentPicker
) -> Filter:
    """Filter active while an input-slot panel is open and has at least one row."""
    # lazy: heavy third-party
    from prompt_toolkit.filters import Condition

    from zrb.llm.presentation.ui.default.app.docking import panel_row_cap

    def is_active() -> bool:
        if not (
            selection.has_active_choice() or agent_picker.has_active_agent_picker()
        ):
            return False
        return panel_row_cap(ui) > 0

    return Condition(is_active)


def hold_redraw_floor(app: "Application", *, turn_running: bool) -> None:
    """Put prompt-toolkit's repaint floor on while a turn runs, and take it off after.

    A running turn invalidates the screen on every streamed chunk, and each
    repaint lays the whole screen out again; the floor keeps that to a steady
    rate. At an idle prompt there is no stream to quiet and the floor would only
    delay a keystroke's echo, so it is off: a large setting makes a running turn
    calmer, never the prompt slower.
    """
    app.min_redraw_interval = redraw_floor_seconds() if turn_running else None


def redraw_floor_seconds() -> float:
    """The shortest gap between two repaints of a running turn, from
    `LLM_UI_MIN_REDRAW_INTERVAL`.

    Read per call, so a changed setting applies to the next repaint. A negative
    value reads as zero: no floor, the pre-throttle behaviour.
    """
    return max(0, CFG.LLM_UI_MIN_REDRAW_INTERVAL) / 1000


def create_prompt_application(
    *,
    layout: Layout,
    keybindings: KeyBindings,
    style: Style,
    capture: GlobalStreamCapture,
) -> Application:
    """Construct the full-screen prompt_toolkit `Application` with fallback sizing."""
    # lazy: heavy third-party
    from prompt_toolkit import Application
    from prompt_toolkit.output import create_output

    try:
        # lazy: heavy third-party
        from prompt_toolkit.clipboard.pyperclip import PyperclipClipboard

        clipboard = PyperclipClipboard()
    except Exception:
        # lazy: heavy third-party
        from prompt_toolkit.clipboard import InMemoryClipboard

        clipboard = InMemoryClipboard()

    output = create_output(stdout=capture.get_original_stdout())
    original_get_size = output.get_size

    def robust_get_size():
        try:
            return original_get_size()
        except Exception:
            # lazy: heavy third-party
            from prompt_toolkit.data_structures import Size

            size = get_terminal_size()
            return Size(rows=size.lines, columns=size.columns)

    output.get_size = robust_get_size

    return Application(
        layout=layout,
        key_bindings=keybindings,
        style=style,
        full_screen=True,
        mouse_support=True,
        output=output,
        clipboard=clipboard,
    )


def create_render_handler(
    *,
    ui: UI,
    selection: UISelection,
    agent_picker: UIAgentPicker,
    side_question: UISideQuestion,
) -> Callable[[Application], None]:
    """Return the `after_render` callback that re-wraps output and guards panels."""
    last_render_error: str | None = None

    def handle_render(_app: Application) -> None:
        nonlocal last_render_error
        try:
            for panel in (selection, agent_picker, side_question):
                panel.fall_back_when_unpaintable()
            if ui.viewing_agent_id is not None:
                agent_picker.sync_output_to_viewed_agent()
            else:
                ui.rewrap_output()
            side_question.rewrap()
        except Exception as e:
            message = f"Output re-wrap skipped: {e}"
            if message != last_render_error:
                last_render_error = message
                logger.warning(message)

    return handle_render
