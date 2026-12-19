import re
import time

from zrb.util.cli import ansi
from zrb.util.cli.ansi import (
    IncrementalAnsiStripper,
    strip_ansi,
    strip_trailing_padding,
)


def test_strip_ansi_removes_color_codes():
    assert strip_ansi("\033[1;34mhello\033[0m") == "hello"


def test_strip_ansi_leaves_plain_text_untouched():
    assert strip_ansi("plain text") == "plain text"


def test_strip_ansi_removes_multiple_sequences():
    styled = "\033[2m🧰 call | Tool {'a': 1}\033[0m\n\033[2m🔠 Executed\033[0m\n"
    assert strip_ansi(styled) == "🧰 call | Tool {'a': 1}\n🔠 Executed\n"


def test_strip_ansi_removes_operating_system_command():
    assert strip_ansi("\033]0;window title\aafter") == "after"


def test_strip_ansi_removes_operating_system_command_closed_by_string_terminator():
    hyperlink = "\033]8;;https://example.com\033\\the link\033]8;;\033\\"
    assert strip_ansi(hyperlink) == "the link"


def test_strip_ansi_removes_carriage_return():
    assert strip_ansi("safe\rEVIL") == "safeEVIL"


def test_strip_ansi_removes_backspace():
    assert strip_ansi("abc\b\b\bXY") == "abcXY"


def test_strip_ansi_keeps_newline_and_tab():
    assert strip_ansi("a\tb\nc") == "a\tb\nc"


def test_strip_ansi_removes_device_control_string():
    assert strip_ansi("\033Pq#0;2;0;0;0\033\\after") == "after"


def test_strip_ansi_removes_unterminated_device_control_string():
    assert strip_ansi("\033Pq#0;2;0;0;0") == ""


def test_strip_ansi_removes_application_program_command():
    assert strip_ansi("\033_Gf=100;AAAA\033\\after") == "after"


def test_strip_ansi_removes_string_terminator_without_its_string():
    assert strip_ansi("\033Pq\nafter\033\\") == "\nafter"


def test_strip_ansi_removes_charset_selection():
    assert strip_ansi("\033(Bplain\033)0text") == "plaintext"


def test_strip_ansi_removes_two_byte_escape():
    assert strip_ansi("before\033cafter") == "beforeafter"
    assert strip_ansi("a\033Db") == "ab"


def test_strip_ansi_removes_lone_escape():
    assert strip_ansi("before\033\nafter") == "before\nafter"


def test_strip_trailing_padding_keeps_trailing_ansi_codes():
    assert strip_trailing_padding("hello   \033[0m   ") == "hello\033[0m"


def test_strip_trailing_padding_keeps_every_trailing_code_in_order():
    assert (
        strip_trailing_padding("x \033[1m \033[31m  \033[0m ")
        == "x\033[1m\033[31m\033[0m"
    )
    assert strip_trailing_padding("\033[0m   ") == "\033[0m"
    assert strip_trailing_padding("   ") == ""
    assert strip_trailing_padding("a\033[31mb  ") == "a\033[31mb"
    assert strip_trailing_padding("a\033[1;m") == "a\033[1;m"
    assert strip_trailing_padding("two\nlines  \n") == "two\nlines"


def test_strip_trailing_padding_is_linear_on_a_long_run_of_blanks():
    started = time.perf_counter()
    assert strip_trailing_padding(" " * 50_000 + "x") == " " * 50_000 + "x"
    assert strip_trailing_padding("x" + " " * 50_000) == "x"
    assert strip_trailing_padding(("\033[0m " * 20_000) + "x") == (
        "\033[0m " * 20_000 + "x"
    )
    assert time.perf_counter() - started < 2


def test_incremental_stripper_strips_a_sequence_split_across_chunks():
    # A chunk boundary can land inside a sequence. Stripping each chunk on its
    # own leaves both halves in the output; the stripper holds the half it was
    # given until the rest arrives.
    stripper = IncrementalAnsiStripper()
    assert stripper.feed("plain \033[3") == "plain "
    assert stripper.feed("1mRED") == "RED"
    assert stripper.flush() == ""


def test_incremental_stripper_releases_an_escape_that_never_completes():
    stripper = IncrementalAnsiStripper()
    assert stripper.feed("\033[31mRED\n\033[") == "RED\n"
    # The held half is never dropped: flush hands it back, stripped the way
    # `strip_ansi` strips it. What survives that is the stripper's grammar, so
    # it is asked rather than spelled here.
    assert stripper.flush() == strip_ansi("\033[")


def test_incremental_stripper_holds_nothing_after_a_complete_sequence():
    stripper = IncrementalAnsiStripper()
    assert stripper.feed("\033[31mRED\033[0m\n") == "RED\n"
    assert stripper.flush() == ""


def test_incremental_stripper_does_not_hold_a_long_text_starting_with_escape():
    # Longer than any sequence a boundary could cut, so it is output the reader
    # must deliver, not something to wait for. What `strip_ansi` makes of the
    # introducer is its own business; what this holds is nothing.
    text = "\033" + "x" * 100
    stripper = IncrementalAnsiStripper()
    assert stripper.feed(text).endswith("x" * 99)
    assert stripper.flush() == ""


def test_the_hold_is_judged_by_the_sequence_not_by_what_strip_ansi_eats(monkeypatch):
    """A stripper that eats a partial introducer must not disarm the hold.

    The hold is judged by the sequence's own grammar, not by whether
    `strip_ansi` left the tail alone: when `strip_ansi` eats a lone or partial
    introducer, a cut tail reads as stripped, the rest of the sequence arrives
    as text, and `31m` prints where a colour code was split.
    """
    greedy = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\[|\x1b")
    monkeypatch.setattr(ansi, "strip_ansi", lambda text: greedy.sub("", text))
    stripper = ansi.IncrementalAnsiStripper()
    assert stripper.feed("plain \033[3") == "plain "
    assert stripper.feed("1mRED") == "RED"
