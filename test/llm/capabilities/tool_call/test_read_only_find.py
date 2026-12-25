"""Which `find` calls only list."""

import shlex

import pytest

from zrb.llm.capabilities.tool_call.read_only_find import is_read_only_find


@pytest.mark.parametrize(
    "command",
    [
        ". -name '*.py'",
        ". -type f -mtime -7 -size +1M",
        "src -maxdepth 2 -iname 'a*' -print0",
        ". \\( -name a -o -name b \\) -not -path './x/*'",
        ". -newer ref -newermt 2020-01-01 -printf '%p\\n'",
    ],
)
def test_listing_predicates_are_read_only(command):
    assert is_read_only_find(shlex.split(command)) is True


@pytest.mark.parametrize(
    "command",
    [
        ". -delete",
        ". -exec rm {} +",
        ". -execdir rm {} +",
        ". -ok rm {} ;",
        ". -okdir rm {} ;",
        ". -fprint out",
        ". -fprint0 out",
        ". -fprintf out %p",
        ". -fls out",
        ". -unknown",
        ". $X",
        ". -name x {a,-delete}",
    ],
)
def test_an_action_or_an_unknown_predicate_is_not_read_only(command):
    assert is_read_only_find(shlex.split(command)) is False
