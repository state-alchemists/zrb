"""Test the memory-reviewer replay harness: isolation, timeouts and compare.

The script is loaded by path because ``scripts/`` is outside the project
Python path; registration in ``sys.modules`` is required by its dataclasses.
"""

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_NAME = "memory_reviewer_replay"
# Loaded once per session and shared: the split test files must see one module,
# because its dataclasses are registered under its name in ``sys.modules``.
replay = sys.modules.get(_NAME)
if replay is None:
    _SPEC = importlib.util.spec_from_file_location(
        _NAME, REPO_ROOT / "scripts" / "memory_reviewer_replay.py"
    )
    assert _SPEC is not None and _SPEC.loader is not None
    replay = importlib.util.module_from_spec(_SPEC)
    sys.modules[_NAME] = replay
    _SPEC.loader.exec_module(replay)


# --- isolation of the reviewer's reads -----------------------------------------


def test_assert_unreadable_refuses_a_work_dir_inside_a_read_root(tmp_path):
    work = tmp_path / "run" / "work" / "replay-x"
    work.mkdir(parents=True)
    with pytest.raises(SystemExit, match="can Read"):
        replay.assert_unreadable(work, [str(tmp_path)])


def test_assert_unreadable_allows_a_work_dir_outside_every_read_root(tmp_path):
    work = tmp_path / "run" / "work"
    work.mkdir(parents=True)
    elsewhere = tmp_path / "checkout"
    elsewhere.mkdir()
    replay.assert_unreadable(work, [str(elsewhere)])
    replay.assert_unreadable(work, ())


# --- timeouts --------------------------------------------------------------------


def test_replay_turn_reports_a_worker_timeout_as_timed_out(tmp_path, monkeypatch):
    import subprocess

    def expire(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(replay, "load_turn_messages", lambda path, entry: [])
    monkeypatch.setattr(
        replay,
        "turn_clock",
        lambda messages, clock, anchor: {"turn_started_at": "", "turn_ended_at": ""},
    )
    monkeypatch.setattr(replay.subprocess, "run", expire)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (tmp_path / "run" / "work").mkdir(parents=True)
    entry = {
        "id": "turn-1",
        "session": "s",
        "category": "chat",
        "tool_calls": 0,
        "prompt_preview": "",
    }
    options = {
        "env": {},
        "clock": "now",
        "anchor": None,
        "model": "",
        "prompt": "",
        "timeout": 1,
        "keep_stores": False,
        "cwd": None,
    }
    result = replay.replay_turn(
        entry, tmp_path / "m.json", tmp_path / "run", snapshot, options
    )
    assert result["timed_out"] is True
    assert result["ok"] is False
    assert "timed out" in result["error"]
    assert replay.summarize([result])["timed_out"] == 1


# --- the run directory stays apart from production ------------------------------


@pytest.mark.parametrize("out", ["notes/memory-v1/replay", "notes", "."])
def test_assert_out_apart_refuses_a_run_dir_sharing_a_tree_with_the_store(
    tmp_path, out
):
    store = tmp_path / "notes" / "memory-v1"
    store.mkdir(parents=True)
    with pytest.raises(SystemExit, match="refusing --out"):
        replay.assert_out_apart(tmp_path / out, [store])


def test_assert_out_apart_allows_a_separate_run_dir(tmp_path):
    store = tmp_path / "notes" / "memory-v1"
    store.mkdir(parents=True)
    replay.assert_out_apart(tmp_path / "runs" / "base", [store, tmp_path / "usage"])


# --- compare flags every memory effect ------------------------------------------


def _effects(diary_text: str = "", tags: tuple = ()) -> dict:
    return {
        "facts_added": [{"id": "f", "kind": "fact", "claim": "c", "tags": list(tags)}],
        "facts_changed": [],
        "facts_forgotten": [],
        "diary": (
            [{"day": "2026-12-16", "action": "changed", "body": diary_text}]
            if diary_text
            else []
        ),
        "weeks_changed": [],
    }


def _write_run(run_dir: Path, effects: dict) -> None:
    run_dir.mkdir()
    (run_dir / "summary.json").write_text("{}", encoding="utf-8")
    row = {
        "id": "t",
        "category": "chat",
        "prompt_preview": "",
        "ok": True,
        "timed_out": False,
        "requests": 1,
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "uncached_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cost": 0.0,
        "rows": [],
        "effects": effects,
        "writes": 1,
        "diary_touched": bool(effects["diary"]),
        "skipped": False,
        "wall_s": 0.0,
    }
    (run_dir / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    "b", [_effects(diary_text="a paragraph"), _effects(tags=("new",))]
)
def test_compare_flags_a_turn_whose_diary_or_fact_fields_differ(tmp_path, capsys, b):
    _write_run(tmp_path / "a", _effects())
    _write_run(tmp_path / "b", b)
    args = argparse.Namespace(
        run_a=str(tmp_path / "a"), run_b=str(tmp_path / "b"), all=False
    )
    replay.cmd_compare(args)
    assert "other effects differ" in capsys.readouterr().out


def test_effects_differ_is_false_for_equal_effects():
    assert not replay.effects_differ(_effects(), _effects())


def test_replay_turn_replaces_a_store_an_earlier_run_kept(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    (run_dir / "work").mkdir(parents=True)
    stale = run_dir / "stores" / "turn-1"
    stale.mkdir(parents=True)
    (stale / "stale.md").write_text("old", encoding="utf-8")
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "fresh.md").write_text("new", encoding="utf-8")

    def finish(command, **kwargs):
        work = Path(command[command.index("--work") + 1])
        (work / "outcome.json").write_text(
            json.dumps(
                {"success": True, "output": "skip", "timed_out": False, "tool_calls": 0}
            ),
            encoding="utf-8",
        )
        return replay.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(replay, "load_turn_messages", lambda path, entry: [])
    monkeypatch.setattr(
        replay,
        "turn_clock",
        lambda messages, clock, anchor: {"turn_started_at": "", "turn_ended_at": ""},
    )
    monkeypatch.setattr(replay.subprocess, "run", finish)
    entry = {
        "id": "turn-1",
        "session": "s",
        "category": "chat",
        "tool_calls": 0,
        "prompt_preview": "",
    }
    options = {
        "env": {},
        "clock": "now",
        "anchor": None,
        "model": "",
        "prompt": "",
        "timeout": 1,
        "keep_stores": True,
        "cwd": None,
    }
    result = replay.replay_turn(entry, tmp_path / "m.json", run_dir, snapshot, options)
    assert result["ok"] is True, result.get("error")
    assert (stale / "fresh.md").exists()
    assert not (stale / "stale.md").exists()


def test_price_for_uses_a_custom_price_given_for_the_qualified_name(monkeypatch):
    monkeypatch.setitem(replay.PRICES, "openai:gpt-4o", (1.0, 0.5, 2.0))
    assert replay.price_for("openai:gpt-4o") == (1.0, 0.5, 2.0)


def test_absolute_pythonpath_resolves_each_entry(tmp_path, monkeypatch):
    import os

    monkeypatch.chdir(tmp_path)
    # An entry that is already absolute on this platform: "/abs/lib" is not on
    # Windows, where it gains a drive letter.
    already = str(tmp_path.parent / "lib")
    joined = os.pathsep.join(["src", already])
    expected = os.pathsep.join([str(tmp_path / "src"), already])
    assert replay.absolute_pythonpath(joined) == expected
    assert replay.absolute_pythonpath("") == ""


def test_compare_lists_modelled_cost_first_as_the_comparable_row(tmp_path, capsys):
    _write_run(tmp_path / "a", _effects())
    _write_run(tmp_path / "b", _effects())
    args = argparse.Namespace(
        run_a=str(tmp_path / "a"), run_b=str(tmp_path / "b"), all=False
    )
    replay.cmd_compare(args)
    rows = [x for x in capsys.readouterr().out.splitlines() if x.startswith("| ")]
    assert rows[2].startswith("| modelled cost / review ($, comparable)")
