"""Which `gh` calls only look something up."""

import shlex

import pytest

from zrb.llm.capabilities.tool_call.read_only_gh import is_read_only_gh


@pytest.mark.parametrize(
    "command",
    [
        "pr view 12 --json state,title -q .state",
        "pr list --state open --limit 5 --author me",
        "pr diff 12 --name-only",
        "pr checks 12",
        "pr status",
        "issue view 3 --comments",
        "issue list -s all -L 10",
        "run view 99 --log-failed",
        "release list",
        "repo view o/r",
        "auth status",
        "api repos/o/r/pulls",
        "api repos/o/r/pulls -X GET",
        "api repos/o/r/pulls -XGET",
        "api repos/o/r/pulls --method=get",
        "api repos/o/r/pulls --method GET --paginate",
        "api repos/o/r/pulls -H 'Accept: application/json' -q '.[0].title'",
        "api repos/o/r/pulls -iq .x",
    ],
)
def test_a_lookup_is_read_only(command):
    assert is_read_only_gh(shlex.split(command)) is True


@pytest.mark.parametrize(
    "command",
    [
        "",
        "api -X POST repos/o/r/issues",
        "api -XPOST repos/o/r/issues",
        "api -XDELETE repos/o/r",
        "api --method=POST repos/o/r/issues",
        "api --method POST repos/o/r/issues",
        "api repos/o/r/issues -f title=x",
        "api repos/o/r/issues -ftitle=x",
        "api repos/o/r/issues -F k=v",
        "api repos/o/r/issues -Fk=v",
        "api repos/o/r/issues --field=a=b",
        "api repos/o/r/issues --field a=b",
        "api repos/o/r/issues --raw-field=a=b",
        "api repos/o/r/issues --input body.json",
        "api repos/o/r/issues --input=body.json",
        "api repos/o/r/issues -X GET -f a=b",
        "api repos/o/r/issues -X",
        "api graphql -f query=x",
        "api $ENDPOINT",
        "pr merge 1",
        "pr create",
        "pr comment 1 -b x",
        "pr close 1",
        "pr view 1 --web",
        "pr checks 1 --watch",
        "issue create",
        "run rerun 1",
        "run cancel 1",
        "release delete v1",
        "repo delete o/r",
        "repo view o/r --unknown",
        "auth status --show-token",
        "auth login",
        "workflow run x",
        "-R o/r pr view 1",
    ],
)
def test_a_write_or_an_unlisted_option_is_not_read_only(command):
    assert is_read_only_gh(shlex.split(command)) is False
