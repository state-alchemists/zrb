from zrb.util.cli.ansi import strip_ansi, strip_trailing_padding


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
