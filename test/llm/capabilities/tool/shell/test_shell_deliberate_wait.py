"""Only a command that is a `sleep` on its own stays in the foreground.

Both exits from a blocked turn — the shell's own timeout and the user's
send-now — ask `_can_adopt` the same question, so the boundary is pinned here
instead of through either trigger. A bare `sleep` is the delay the caller wrote
on purpose; a `sleep` that guards later work in the same command is a poll, and
moving all of it reorders nothing.
"""

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.shell.command import _can_adopt, _is_deliberate_wait


@pytest.fixture(autouse=True)
def adoption_enabled(monkeypatch):
    """The predicate is the subject here; the allowance is not."""
    monkeypatch.setattr(CFG, "LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS", 1800)


@pytest.mark.parametrize(
    "command",
    [
        "sleep 30",
        "sleep 1.2",
        "/bin/sleep 30",
        "sleep 5 # a comment",
        "sleep 5 # a comment with ; and ' in it",
        "sleep 300 # wait for the service\n# no second command",
        "sleep 300\n# done\n# and done",
        "sleep 300 ; # done",
        "sleep 300;# done",
        "sleep 300;# done\n# and done",
        "# a note\nsleep 300",
        "sleep 5 ';'",
        "sleep 30 2>&1",
        "sleep 30 2>& 1",
        "sleep 30 >& 2",
        "sleep 30 1<& 0",
        "sleep 30 > /dev/null 2>&1",
        "sleep 30 &> /tmp/sleep.log",
        "sleep 30 &>> /tmp/sleep.log",
        "sleep 30 >| /tmp/sleep.log",
        "sleep 30 2>| /tmp/sleep.log",
        "  sleep 30  ",
        "sleep 30;",
        "sleep 30 ; ",
        "sleep 30\n",
        "sleep 30 \\\n2>&1",
    ],
)
def test_a_command_that_is_only_a_sleep_is_a_deliberate_wait(command):
    assert _is_deliberate_wait(command)
    assert not _can_adopt(command)


@pytest.mark.parametrize(
    "command",
    [
        "sleep 240; gh pr checks",
        "sleep 240 && gh pr checks",
        "sleep 240 || true",
        "sleep 240 | cat",
        "sleep 240 |& cat",
        "sleep 240 & wait",
        "sleep 240 & > /tmp/sleep.log",
        "sleep 240 2>& 1 & wait",
        "sleep 240\ngg pr checks",
        "sleep 240 # note\ngg pr checks",
        "sleep 240;# note\necho done",
        "sleep 240 2>&1 | cat",
        "gh pr checks",
        "printf 'sleep 10;'",
        "sleep 30 $(cat delay)",
        'sleep 30 "$(sleep 600)"',
        "sleep 30 $(sleep 600)",
        "sleep 30 `date`",
        "",
        "   ",
    ],
)
def test_a_wait_guarding_work_is_a_poll_not_a_deliberate_wait(command):
    assert not _is_deliberate_wait(command)
    assert _can_adopt(command)
