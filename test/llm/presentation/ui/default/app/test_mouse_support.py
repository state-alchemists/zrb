"""The mouse setting reaches the Application, and hover tracking stays off."""

import io
from unittest.mock import MagicMock, patch

import pytest
from prompt_toolkit.output.vt100 import Vt100_Output

from zrb.config.config import CFG
from zrb.llm.presentation.ui.default.app.application import (
    create_prompt_application,
    limit_mouse_tracking,
)


def _build_application_with(monkeypatch, enabled: bool):
    monkeypatch.setattr(CFG, "LLM_UI_MOUSE_SUPPORT_ENABLED", enabled, raising=False)
    with (
        patch("prompt_toolkit.Application") as application,
        patch("prompt_toolkit.output.create_output"),
    ):
        create_prompt_application(
            layout=MagicMock(),
            keybindings=MagicMock(),
            style=MagicMock(),
            capture=MagicMock(),
        )
    return application.call_args.kwargs


@pytest.mark.parametrize("enabled", [True, False])
def test_the_setting_decides_mouse_support(monkeypatch, enabled):
    kwargs = _build_application_with(monkeypatch, enabled)
    assert kwargs["mouse_support"] is enabled


def test_mouse_support_is_on_by_default():
    assert CFG.LLM_UI_MOUSE_SUPPORT_ENABLED is True


class _Stdout(io.StringIO):
    def isatty(self):
        return True


def _vt100_output():
    stdout = _Stdout()
    return Vt100_Output(stdout, lambda: MagicMock(rows=24, columns=80)), stdout


def _written(output, stdout):
    output.flush()
    return stdout.getvalue()


def test_enabling_asks_for_button_drag_not_every_hover():
    output, stdout = _vt100_output()
    limit_mouse_tracking(output)
    output.enable_mouse_support()
    written = _written(output, stdout)
    assert "\x1b[?1000h" in written and "\x1b[?1006h" in written
    assert written.index("\x1b[?1003l") > written.index("\x1b[?1003h")
    assert written.endswith("\x1b[?1002h")


def test_disabling_switches_drag_tracking_off_too():
    output, stdout = _vt100_output()
    limit_mouse_tracking(output)
    output.disable_mouse_support()
    written = _written(output, stdout)
    for mode in ("1000", "1002", "1003", "1006", "1015"):
        assert f"\x1b[?{mode}l" in written


def test_an_output_that_is_not_vt100_is_left_alone():
    output = MagicMock()
    original = output.enable_mouse_support
    limit_mouse_tracking(output)
    assert output.enable_mouse_support is original
