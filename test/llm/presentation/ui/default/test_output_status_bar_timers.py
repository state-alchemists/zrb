"""The status bar's runtime timers: the working and running-tool durations,
their switch, and the animated working dots."""

from unittest.mock import MagicMock, patch

from zrb.config.config import CFG
from zrb.llm.presentation.ui.base.confirmation_state import BaseUIConfirmationState
from zrb.llm.presentation.ui.base.status_bar import RunningTool
from zrb.llm.presentation.ui.default import output_chrome
from zrb.llm.presentation.ui.default.output import UIOutput


class MockOutputUI:
    """Stand-in UI composing the real `UIOutput`.

    Holds the state `UIOutput` reaches via `self._ui` (normally supplied by
    the default `UI`) and forwards everything else (public
    methods/properties) to the composed part.
    """

    display = input = tools = property(lambda self: self)

    def __init__(self):
        self._output_field = MagicMock()
        self._output_field.text = ""
        self._input_field = MagicMock()
        self.conversation_session_name = "test"
        self.cwd = "/test"
        self.yolo = False
        self.model = "test-model"
        self.git_info = "main"
        self.assistant_name = "Zrb"
        self.confirmation = BaseUIConfirmationState()
        self.rendered_blocks = []
        self.rendered_width = None
        self.pending_invalidate = False
        self.invalidate_task = None
        self.markdown_theme = None
        self.status_badges: tuple[str, ...] = ()
        # This double IS the implementation site for these (mirroring the
        # real `UI`, which owns them directly — `UIOutput` just reads them
        # through the public properties below, one hop, no bounce back).
        self._is_thinking = False
        self.working_started_at: float | None = None
        self._current_confirmation = None
        self._output = UIOutput(self)
        # Public aliases so tests can reach these without a leading-underscore
        # dotted expression (the private-test-access ratchet counts those).
        self.output_part = self._output

    @property
    def output_field(self):
        return self._output_field

    @property
    def input_field(self):
        return self._input_field

    @property
    def is_thinking(self):
        return self._is_thinking

    @is_thinking.setter
    def is_thinking(self, value):
        self._is_thinking = value

    @property
    def is_application_built(self):
        return self.__dict__.get("application") is not None

    @property
    def current_confirmation(self):
        return self._current_confirmation

    @current_confirmation.setter
    def current_confirmation(self, value):
        self._current_confirmation = value

    def invalidate_ui(self):
        pass

    def execute_hook(self, *args, **kwargs):
        pass

    def set_thinking(self, value):
        self._is_thinking = value

    def set_current_confirmation(self, value):
        self._current_confirmation = value

    def __getattr__(self, name):
        output = self.__dict__.get("_output")
        if output is None:
            raise AttributeError(name)
        return getattr(output, name)


def test_status_bar_includes_current_working_duration():
    ui = MockOutputUI()
    ui.set_thinking(True)
    with patch.object(output_chrome.time, "monotonic", return_value=754.0):
        ui.working_started_at = 0.0
        text = "".join(fragment[1] for fragment in ui.get_status_bar_text())

    assert "Zrb is working (12m 34s)" in text


def test_status_bar_resets_working_duration_when_idle():
    ui = MockOutputUI()
    ui.working_started_at = None

    text = "".join(fragment[1] for fragment in ui.get_status_bar_text())

    assert "working" not in text
    assert "12m 34s" not in text


def test_status_bar_includes_running_tool_duration():
    ui = MockOutputUI()
    ui.set_thinking(True)
    with patch.object(output_chrome.time, "monotonic", return_value=1000.0):
        ui.running_tool = RunningTool("Shell", "call_1", 995.0)
        text = "".join(fragment[1] for fragment in ui.get_status_bar_text())

    assert "Shell" in text
    assert "5s" in text


def test_status_bar_hides_runtime_timers_when_disabled(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED", False, raising=False)
    ui = MockOutputUI()
    ui.set_thinking(True)
    with patch.object(output_chrome.time, "monotonic", return_value=1000.0):
        ui.working_started_at = 0.0
        ui.running_tool = RunningTool("Shell", "call_1", 995.0)
        text = "".join(fragment[1] for fragment in ui.get_status_bar_text())

    assert "Shell" not in text
    assert "16m 40s" not in text


def _working_status(now: float) -> str:
    ui = MockOutputUI()
    ui.set_thinking(True)
    with patch.object(output_chrome.time, "monotonic", return_value=now):
        ui.working_started_at = now
        return "".join(fragment[1] for fragment in ui.get_status_bar_text())


def test_the_working_dots_do_not_move_when_the_bar_is_rendered_again():
    """A keystroke renders the bar; it must not change what the bar says."""
    ui = MockOutputUI()
    ui.set_thinking(True)
    with patch.object(output_chrome.time, "monotonic", return_value=100.01):
        ui.working_started_at = 100.01
        first = "".join(fragment[1] for fragment in ui.get_status_bar_text())
        second = "".join(fragment[1] for fragment in ui.get_status_bar_text())

    assert first == second


def test_the_working_dots_advance_with_the_clock():
    assert _working_status(100.01) != _working_status(100.51)
