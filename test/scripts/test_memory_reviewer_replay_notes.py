"""Test the memory-reviewer replay harness: the sandbox, rebuilt notes and --store-from.

The script is loaded by path because ``scripts/`` is outside the project
Python path; registration in ``sys.modules`` is required by its dataclasses.
"""

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import KIND_LOOP, Diary, Fact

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

ANCHOR = "2026-12-16T06:20:00+00:00"


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    """A tiny store with one open loop and today's page, never the real one."""
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "snap"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()
    store.save_fact(
        Fact(
            id="cert",
            claim="I owe a cert rotation.",
            kind=KIND_LOOP,
            updated="2026-12-15T09:00:00",
        )
    )
    store.save_diary(Diary(id="2026-12-16", claim="A day.", body="Wrote it down."))
    return tmp_path / "snap"


def _protect_real_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(replay, "real_store_dir", lambda: tmp_path / "real-store")
    monkeypatch.setattr(replay, "real_notes_dir", lambda: tmp_path / "real-notes")
    monkeypatch.setattr(replay, "real_usage_dir", lambda: tmp_path / "real-usage")


def _manifest(tmp_path) -> tuple[Path, dict]:
    messages = [
        ModelRequest(parts=[UserPromptPart(content="rotate the cert")]),
        ModelResponse(parts=[TextPart(content="done")]),
    ]
    entry = {"id": "t1", "category": "chat", "hash": replay.turn_hash(messages)}
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps({"turns": [entry]}), encoding="utf-8")
    sidecar = replay.turns_dir(manifest)
    sidecar.mkdir()
    (sidecar / "t1.json").write_text(
        json.dumps(replay.to_jsonable_python(messages)), encoding="utf-8"
    )
    return manifest, entry


def _run_dir(tmp_path, snapshot_dir, manifest, name="run", **config) -> Path:
    run = tmp_path / name
    run.mkdir()
    replay.shutil.copytree(snapshot_dir, run / "store_snapshot")
    (run / "config.json").write_text(
        json.dumps(
            {
                "manifest": str(manifest),
                "clock": "now",
                "anchor": ANCHOR,
                "env": {},
                **config,
            }
        ),
        encoding="utf-8",
    )
    return run


# --- the sandbox ------------------------------------------------------------------


def test_make_sandbox_copies_the_snapshot_without_its_state_and_git(tmp_path):
    source = tmp_path / "snapshot"
    (source / "facts").mkdir(parents=True)
    (source / "facts" / "a.md").write_text("fact", encoding="utf-8")
    (source / ".state").mkdir()
    (source / ".git").mkdir()
    (source / ".lock").write_text("", encoding="utf-8")
    parent = tmp_path / "parent"
    parent.mkdir()
    box = replay.make_sandbox(source, parent, "t-")
    assert box.work.parent == parent and box.store == box.notes / "memory-v1"
    assert (box.store / "facts" / "a.md").read_text(encoding="utf-8") == "fact"
    assert not (box.store / ".state").exists() and not (box.store / ".git").exists()
    assert not (box.store / ".lock").exists()
    assert (box.notes / ".version").read_text(encoding="utf-8") == "1\n"
    assert box.usage.is_dir()


def test_make_sandbox_removes_its_work_dir_when_the_copy_fails(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    with pytest.raises(FileNotFoundError):
        replay.make_sandbox(tmp_path / "missing", parent, "t-")
    assert list(parent.iterdir()) == []


def test_sandbox_env_points_zrb_into_the_box_whatever_the_extra_says(tmp_path):
    source = tmp_path / "snapshot"
    source.mkdir()
    box = replay.make_sandbox(source, tmp_path, "t-")
    env = replay.sandbox_env(
        box, {"KEEP": "1", "ZRB_LLM_MEMORY_DIR": "/elsewhere", "PYTHONPATH": "src"}
    )
    assert env["KEEP"] == "1"
    assert env["ZRB_LLM_MEMORY_DIR"] == str(box.store)
    assert env["ZRB_LLM_NOTES_DIR"] == str(box.notes)
    assert env["ZRB_LLM_USAGE_DIR"] == str(box.usage)
    assert env["ZRB_LLM_MEMORY_GIT_ENABLED"] == "off"
    assert os.path.isabs(env["PYTHONPATH"])


# --- the rebuilt note --------------------------------------------------------------


def test_rebuild_notes_gives_the_note_the_reviewer_was_handed(
    tmp_path, monkeypatch, snapshot
):
    """The note is the hook's own: the day, the hours of the clock told, the loops."""
    _protect_real_paths(monkeypatch, tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    manifest, entry = _manifest(tmp_path)
    run = _run_dir(tmp_path, snapshot, manifest)
    before = replay.snapshot_digest(run / "store_snapshot")

    notes = replay.rebuild_notes(run, manifest, [entry], 120)

    note = notes["t1"]
    assert "Today is `2026-12-16`" in note
    assert "06:20" in note and "the turn ran from" in note
    assert "1 loops are open" in note and "I owe a cert rotation." in note
    assert replay.snapshot_digest(run / "store_snapshot") == before
    assert list(scratch.iterdir()) == []


def test_rebuild_notes_follows_the_clock_the_run_told_the_reviewer(
    tmp_path, monkeypatch, snapshot
):
    _protect_real_paths(monkeypatch, tmp_path)
    manifest, entry = _manifest(tmp_path)
    run = _run_dir(
        tmp_path, snapshot, manifest, clock="now", anchor="2026-12-17T23:45:00+00:00"
    )
    note = replay.rebuild_notes(run, manifest, [entry], 120)["t1"]
    assert "Today is `2026-12-17`" in note and "23:45" in note


def test_rebuild_notes_needs_no_turns_and_no_subprocess(
    tmp_path, monkeypatch, snapshot
):
    manifest, _ = _manifest(tmp_path)
    run = _run_dir(tmp_path, snapshot, manifest)

    def boom(*args, **kwargs):
        raise AssertionError("no subprocess for no turns")

    monkeypatch.setattr(replay.subprocess, "run", boom)
    assert replay.rebuild_notes(run, manifest, [], 5) == {}


def test_rebuild_notes_stops_with_the_workers_error_and_cleans_up(
    tmp_path, monkeypatch, snapshot
):
    _protect_real_paths(monkeypatch, tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    manifest, entry = _manifest(tmp_path)
    run = _run_dir(tmp_path, snapshot, manifest)
    seen: dict = {}

    def fail(command, **kwargs):
        seen["command"], seen["env"] = command, kwargs["env"]
        return replay.subprocess.CompletedProcess(command, 3, "", "boom")

    monkeypatch.setattr(replay.subprocess, "run", fail)
    with pytest.raises(SystemExit, match="exit 3: boom"):
        replay.rebuild_notes(run, manifest, [entry], 5)
    assert "_notes" in seen["command"]
    assert seen["env"]["ZRB_LLM_MEMORY_GIT_ENABLED"] == "off"
    assert str(scratch) in seen["env"]["ZRB_LLM_MEMORY_DIR"]
    assert list(scratch.iterdir()) == []


def test_rebuild_notes_refuses_a_run_that_kept_no_snapshot(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    with pytest.raises(SystemExit, match="no store_snapshot"):
        replay.rebuild_notes(run, tmp_path / "m.json", [{"id": "t1"}], 5)


# --- --store-from -------------------------------------------------------------------


def _run_args(tmp_path, out, *extra) -> list[str]:
    manifest = tmp_path / "empty.json"
    manifest.write_text(json.dumps({"turns": []}), encoding="utf-8")
    return ["run", "--manifest", str(manifest), "--out", str(out), *extra]


@pytest.fixture
def live(tmp_path, monkeypatch):
    store_dir, usage = tmp_path / "live" / "memory-v1", tmp_path / "live" / "usage"
    (store_dir / "facts").mkdir(parents=True)
    (store_dir / "facts" / "x.md").write_text("first", encoding="utf-8")
    usage.mkdir()
    monkeypatch.setattr(replay, "real_store_dir", lambda: store_dir)
    monkeypatch.setattr(replay, "real_notes_dir", lambda: tmp_path / "live")
    monkeypatch.setattr(replay, "real_usage_dir", lambda: usage)
    return store_dir


def test_run_store_from_reuses_the_first_runs_snapshot_not_the_live_store(
    tmp_path, live, capsys
):
    first = tmp_path / "runs" / "first"
    assert replay.main(_run_args(tmp_path, first)) == 0
    (live / "facts" / "x.md").write_text("the live store moved on", encoding="utf-8")
    second = tmp_path / "runs" / "second"

    assert replay.main(_run_args(tmp_path, second, "--store-from", str(first))) == 0

    copied = second / "store_snapshot" / "facts" / "x.md"
    assert copied.read_text(encoding="utf-8") == "first"
    config = json.loads((second / "config.json").read_text(encoding="utf-8"))
    assert config["store_from"] == str(first.resolve())
    assert json.loads((first / "config.json").read_text())["store_from"] is None
    assert replay.snapshot_digest(first / "store_snapshot") == replay.snapshot_digest(
        second / "store_snapshot"
    )
    assert not replay.warn_if_stores_differ(first, second)
    capsys.readouterr()


def test_run_store_from_refuses_a_dir_with_no_snapshot(tmp_path, live):
    empty = tmp_path / "empty-run"
    empty.mkdir()
    out = tmp_path / "runs" / "second"
    with pytest.raises(SystemExit, match="no store_snapshot"):
        replay.main(_run_args(tmp_path, out, "--store-from", str(empty)))
    assert not out.exists()


def test_run_store_from_its_own_dir_is_refused_and_leaves_the_snapshot(tmp_path, live):
    run = tmp_path / "runs" / "same"
    assert replay.main(_run_args(tmp_path, run)) == 0
    with pytest.raises(SystemExit, match="refusing --store-from"):
        replay.main(_run_args(tmp_path, run, "--store-from", str(run)))
    assert (run / "store_snapshot" / "facts" / "x.md").read_text() == "first"


# --- two runs that did not start from one store -----------------------------------------


def test_snapshot_digest_ignores_mtimes_and_state_and_sees_content(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    for root in (one, two):
        (root / "facts").mkdir(parents=True)
        (root / "facts" / "a.md").write_text("same", encoding="utf-8")
    (two / ".state").mkdir()
    (two / ".state" / "noise").write_text("x", encoding="utf-8")
    os.utime(two / "facts" / "a.md", (1, 1))
    assert replay.snapshot_digest(one) == replay.snapshot_digest(two)
    (two / "facts" / "a.md").write_text("changed", encoding="utf-8")
    assert replay.snapshot_digest(one) != replay.snapshot_digest(two)


def test_warn_if_stores_differ_names_store_from_on_stderr(tmp_path, capsys):
    runs = []
    for name, text in (("a", "one"), ("b", "other")):
        run = tmp_path / name
        (run / "store_snapshot").mkdir(parents=True)
        (run / "store_snapshot" / "x.md").write_text(text, encoding="utf-8")
        runs.append(run)
    assert replay.warn_if_stores_differ(*runs) is True
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        "different stores" in captured.err and f"--store-from {runs[0]}" in captured.err
    )
