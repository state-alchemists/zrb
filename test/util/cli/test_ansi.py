from zrb.util.cli.ansi import IncrementalAnsiStripper, strip_ansi


def test_strip_ansi_removes_color_codes():
    assert strip_ansi("\033[1;34mhello\033[0m") == "hello"


def test_strip_ansi_leaves_plain_text_untouched():
    assert strip_ansi("plain text") == "plain text"


def test_strip_ansi_removes_multiple_sequences():
    styled = "\033[2m🧰 call | Tool {'a': 1}\033[0m\n\033[2m🔠 Executed\033[0m\n"
    assert strip_ansi(styled) == "🧰 call | Tool {'a': 1}\n🔠 Executed\n"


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
    assert stripper.flush() == "\033["


def test_incremental_stripper_holds_nothing_after_a_complete_sequence():
    stripper = IncrementalAnsiStripper()
    assert stripper.feed("\033[31mRED\033[0m\n") == "RED\n"
    assert stripper.flush() == ""


def test_incremental_stripper_does_not_hold_a_long_text_starting_with_escape():
    # Longer than any sequence a boundary could cut, so it is output the reader
    # must deliver, not something to wait for.
    text = "\033" + "x" * 100
    stripper = IncrementalAnsiStripper()
    assert stripper.feed(text) == text
    assert stripper.flush() == ""
