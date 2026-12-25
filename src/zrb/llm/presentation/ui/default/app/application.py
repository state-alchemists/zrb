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
    from prompt_toolkit.output import Output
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


def redraw_floor_seconds() -> float:
    """The shortest gap between two repaints caused by streamed output, from
    `LLM_UI_MIN_REDRAW_INTERVAL`.

    Read per call, so a changed setting applies to the next repaint. A negative
    value reads as zero: no floor, the pre-throttle behaviour. Only the
    transcript pane's repaints wait this long; see `create_output_field`.
    """
    return max(0, CFG.LLM_UI_MIN_REDRAW_INTERVAL) / 1000


def limit_mouse_tracking(output: "Output") -> None:
    """Report mouse motion only while a button is held (xterm mode 1002).

    prompt-toolkit asks a VT100 terminal for every motion (mode 1003), so each
    hover movement is sent to, and parsed by, zrb. Nothing here uses hover;
    clicks, the wheel and drag selection all work from 1002. The disable side
    must switch 1002 off too, or it would outlive the app.
    """
    # lazy: heavy third-party
    from prompt_toolkit.output.vt100 import Vt100_Output

    if not isinstance(output, Vt100_Output):
        return
    enable, disable = output.enable_mouse_support, output.disable_mouse_support

    def enable_mouse_support() -> None:
        enable()
        output.write_raw("\x1b[?1003l")
        output.write_raw("\x1b[?1002h")

    def disable_mouse_support() -> None:
        disable()
        output.write_raw("\x1b[?1002l")

    output.enable_mouse_support = enable_mouse_support
    output.disable_mouse_support = disable_mouse_support


_SYNC_BEGIN = "\x1b[?2026h"
_SYNC_END = "\x1b[?2026l"


def synchronize_output(output: "Output") -> None:
    """Bracket every non-empty flush of a VT100 output in synchronized output
    (DEC private mode 2026), so the terminal presents each frame atomically.

    prompt-toolkit paints a frame as many small writes that the terminal may
    show half-drawn when another program redraws at the same moment. A
    terminal that does not know mode 2026 ignores it. Begin and end go out in
    the same write as the frame, so the mode never outlives a flush, on exit,
    on a crash or while `run_in_terminal` hands the terminal to a subprocess.

    prompt-toolkit has no public way to ask whether a flush has anything to
    write, so this reads its `_buffer` list; where that is missing or is not a
    list, the output is left as it was.
    """
    # lazy: heavy third-party
    from prompt_toolkit.output.vt100 import Vt100_Output

    if not isinstance(output, Vt100_Output):
        return
    if not isinstance(getattr(output, "_buffer", None), list):
        return
    flush = output.flush

    def flush_in_one_frame() -> None:
        pending = getattr(output, "_buffer", None)
        if isinstance(pending, list) and pending:
            pending.insert(0, _SYNC_BEGIN)
            pending.append(_SYNC_END)
        flush()

    output.flush = flush_in_one_frame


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
    limit_mouse_tracking(output)
    if CFG.LLM_UI_SYNCHRONIZED_OUTPUT_ENABLED:
        synchronize_output(output)

    return Application(
        layout=layout,
        key_bindings=keybindings,
        style=style,
        full_screen=True,
        mouse_support=CFG.LLM_UI_MOUSE_SUPPORT_ENABLED,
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
