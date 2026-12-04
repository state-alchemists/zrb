"""The name in the status line while a hook holds the turn.

The seam is tested where it is written rather than through a whole run: the
badge is three lines of wiring between the manager's observer and the status
bar, and a full turn would prove the model call, not the wiring.
"""

from types import SimpleNamespace

from zrb.llm.engine.agent.run.runner import _HOOK_BADGE_KEY, _hook_status_badge


def _recording_ui():
    badges: list[tuple[str, str | None]] = []
    ui = SimpleNamespace(
        display=SimpleNamespace(
            set_status_badge=lambda key, text: badges.append((key, text))
        )
    )
    return ui, badges


def test_the_name_goes_up_while_the_hook_runs_and_comes_down_after():
    ui, badges = _recording_ui()

    report = _hook_status_badge(ui)
    report("finish-nudge", True)
    report("finish-nudge", False)

    assert badges == [(_HOOK_BADGE_KEY, "finish-nudge"), (_HOOK_BADGE_KEY, None)]


def test_each_hook_replaces_the_last_one_by_name():
    ui, badges = _recording_ui()

    report = _hook_status_badge(ui)
    report("memory-week", True)
    report("memory-week", False)
    report("finish-nudge", True)

    assert badges[-1] == (_HOOK_BADGE_KEY, "finish-nudge")
