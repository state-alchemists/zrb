import pytest

from zrb.util.todo.duration import add_duration, format_duration, parse_duration


def test_duration_parsing():
    assert parse_duration("1h") == 3600
    assert parse_duration("1m") == 60
    assert parse_duration("1h30m") == 5400
    assert parse_duration("1d") == 86400


def test_add_duration():
    assert add_duration("1h", "30m") == "1h30m"
    assert add_duration("50m", "20m") == "1h10m"


class TestDurationFunctions:
    """Tests for duration parsing edge cases."""

    def test_parse_duration_complex(self):
        assert parse_duration("1w2d3h4m5s") == 604800 + 172800 + 10800 + 240 + 5

    def test_parse_duration_zero(self):
        assert parse_duration("") == 0

    def test_parse_duration_months(self):
        # M = months (2592000 seconds each)
        assert parse_duration("1M") == 2592000

    def test_format_duration_zero(self):
        assert format_duration(0) == "0s"


@pytest.mark.parametrize(
    "text, seconds",
    [
        ("1h", 3600),
        ("1m", 60),
        ("1h30m", 5400),
        ("1w2d3h4m5s", 604800 + 172800 + 10800 + 240 + 5),
        ("1M", 2592000),
        ("30d", 30 * 86400),
        ("2w", 2 * 604800),
        ("1h 30m", 5400),
        ("0", 0),
        ("0s", 0),
        ("", 0),
    ],
)
def test_every_form_the_grammar_accepts_reads_the_same(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["1month", "1 month", "1.5d", "-30m"])
def test_a_value_outside_the_grammar_is_refused_rather_than_partly_read(text):
    """The whole string has to match: a unit the grammar does not know, a
    fractional count and a sign are refused instead of read as the part that
    did match."""
    with pytest.raises(ValueError) as error:
        parse_duration(text)
    message = str(error.value)
    assert f"Invalid duration {text!r}" in message
    assert "s, m, h, d, w, or M for months" in message


def test_a_refused_value_names_the_setting_that_carried_it():
    with pytest.raises(ValueError) as error:
        parse_duration("1month", "ZRB_LLM_HISTORY_RETENTION")
    assert "ZRB_LLM_HISTORY_RETENTION" in str(error.value)
