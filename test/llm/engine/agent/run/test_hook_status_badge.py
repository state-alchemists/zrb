"""The name in the status line while a hook holds the turn.

The seam is tested where it is written rather than through a whole run: the
badge is a few lines between the manager's observer and the status bar, and a
full turn would prove the model call, not the wiring.

Two rules are pinned here. The badge is drawn on the loop, not where the hook
is called, so a status line can never fail a hook chain. And its key names the
run, so a run that finishes cannot clear the name of one still working on the
same screen.

Every test runs inside a loop, and the assertion after `sleep(0)` is the
drawing itself.
"""

import asyncio
from types import SimpleNamespace

import pytest

from zrb.llm.contracts.shared.agent_state import current_agent_run_scope
from zrb.llm.engine.agent.run.runner import (
    _HOOK_BADGE_KEY_PREFIX,
    _hook_status_badge,
)


def _recording_ui():
    badges: list[tuple[str, str | None]] = []
    ui = SimpleNamespace(
        display=SimpleNamespace(
            set_status_badge=lambda key, text: badges.append((key, text))
        )
    )
    return ui, badges


@pytest.mark.asyncio
async def test_the_name_goes_up_while_the_hook_runs_and_comes_down_after():
    ui, badges = _recording_ui()

    report = _hook_status_badge(ui)
    report("finish-nudge", True)
    report("finish-nudge", False)
    await asyncio.sleep(0)

    keys = {key for key, _text in badges}
    assert len(keys) == 1, "both ends of one run must use one key"
    assert keys.pop().startswith(_HOOK_BADGE_KEY_PREFIX)
    assert [text for _key, text in badges] == ["finish-nudge", None]


@pytest.mark.asyncio
async def test_each_hook_replaces_the_last_one_by_name():
    ui, badges = _recording_ui()

    report = _hook_status_badge(ui)
    report("memory-week", True)
    report("memory-week", False)
    report("finish-nudge", True)
    await asyncio.sleep(0)

    assert badges[-1][1] == "finish-nudge"


@pytest.mark.asyncio
async def test_two_runs_on_one_screen_do_not_clear_each_other():
    """A turn and the sub-agent it delegated share a screen. The parent
    finishing must not take the child's name off the line."""
    ui, badges = _recording_ui()
    report = _hook_status_badge(ui)

    def says(scope: str, name: str, running: bool) -> None:
        token = current_agent_run_scope.set(scope)
        try:
            report(name, running)
        finally:
            current_agent_run_scope.reset(token)

    says("parent-run", "finish-nudge", True)
    says("child-run", "memory-reviewer", True)
    says("parent-run", "finish-nudge", False)
    await asyncio.sleep(0)

    cleared = [key for key, text in badges if text is None]
    assert cleared == [_HOOK_BADGE_KEY_PREFIX + "parent-run"]
    assert (
        _HOOK_BADGE_KEY_PREFIX + "child-run",
        "memory-reviewer",
    ) in badges, "the child is still working and still named"


@pytest.mark.asyncio
async def test_a_raising_status_bar_reports_to_the_loop_not_the_hook():
    """A closed window raises when it is drawn on. That failure reaches the
    loop's handler; the hook that is about to run never sees it."""

    def exploding_badge(key, text):
        raise RuntimeError("this window is gone")

    failures: list[dict] = []
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: failures.append(context))
    try:
        ui = SimpleNamespace(display=SimpleNamespace(set_status_badge=exploding_badge))
        report = _hook_status_badge(ui)

        report("finish-nudge", True)
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous_handler)

    assert failures, "the failure must be reported to the loop, not raised"
