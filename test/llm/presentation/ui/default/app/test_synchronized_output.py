"""Each frame prompt-toolkit flushes is bracketed in synchronized output."""

import io
from unittest.mock import MagicMock, patch

from prompt_toolkit.output.vt100 import Vt100_Output

from zrb.config.config import CFG
from zrb.llm.presentation.ui.default.app.application import (
    create_prompt_application,
    synchronize_output,
)

BEGIN = "\x1b[?2026h"
END = "\x1b[?2026l"


class _Stdout(io.StringIO):
    def isatty(self):
        return True


def _vt100_output(cls=Vt100_Output):
    stdout = _Stdout()
    return cls(stdout, lambda: MagicMock(rows=24, columns=80)), stdout


def test_a_frame_is_one_write_between_begin_and_end():
    output, stdout = _vt100_output()
    synchronize_output(output)
    output.write("frame")
    output.write_raw("\x1b[H")
    output.flush()
    assert stdout.getvalue() == f"{BEGIN}frame\x1b[H{END}"


def test_each_flush_is_bracketed_on_its_own():
    output, stdout = _vt100_output()
    synchronize_output(output)
    output.write("a")
    output.flush()
    output.write("b")
    output.flush()
    assert stdout.getvalue() == f"{BEGIN}a{END}{BEGIN}b{END}"


def test_an_empty_flush_writes_nothing():
    output, stdout = _vt100_output()
    synchronize_output(output)
    output.flush()
    output.flush()
    assert stdout.getvalue() == ""


def test_an_output_that_is_not_vt100_is_left_alone():
    output = MagicMock()
    original = output.flush
    synchronize_output(output)
    assert output.flush is original


def test_an_output_without_a_buffer_list_degrades_to_plain_flush():
    class _Unbuffered(Vt100_Output):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._buffer = ()

    output, _ = _vt100_output(_Unbuffered)
    synchronize_output(output)
    assert "flush" not in vars(output)


def _build_application_with(monkeypatch, enabled: bool):
    monkeypatch.setattr(CFG, "LLM_UI_SYNCHRONIZED_OUTPUT_ENABLED", enabled)
    output, stdout = _vt100_output()
    with (
        patch("prompt_toolkit.Application"),
        patch("prompt_toolkit.output.create_output", return_value=output),
    ):
        create_prompt_application(
            layout=MagicMock(),
            keybindings=MagicMock(),
            style=MagicMock(),
            capture=MagicMock(),
        )
    output.write("frame")
    output.flush()
    return stdout.getvalue()


def test_the_setting_on_brackets_the_application_output(monkeypatch):
    assert _build_application_with(monkeypatch, True) == f"{BEGIN}frame{END}"


def test_the_setting_off_leaves_the_bytes_unchanged(monkeypatch):
    assert _build_application_with(monkeypatch, False) == "frame"


def test_the_setting_is_on_by_default():
    assert CFG.LLM_UI_SYNCHRONIZED_OUTPUT_ENABLED is True
