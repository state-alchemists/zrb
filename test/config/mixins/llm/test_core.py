"""Tests for `zrb.config.mixins.llm.core`."""

import typing

import pytest

from zrb.config.mixins.llm.core import _THINKING_EFFORTS, parse_thinking_level


def test_thinking_efforts_match_pydantic_ais_thinking_effort():
    # lazy: heavy third-party
    from pydantic_ai.settings import ThinkingEffort

    assert _THINKING_EFFORTS == frozenset(typing.get_args(ThinkingEffort))


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("max", "max"),
        (" MAX ", "max"),
        ("xhigh", "xhigh"),
        ("minimal", "minimal"),
        ("true", True),
        ("off", False),
    ],
)
def test_parse_thinking_level_keeps_an_effort_and_parses_the_rest_as_a_boolean(
    raw, expected
):
    assert parse_thinking_level(raw) == expected
