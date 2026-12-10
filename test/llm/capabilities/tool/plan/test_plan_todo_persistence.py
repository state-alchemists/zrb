"""Where `TodoManager` persists a session's todos (`zrb/llm/capabilities/tool/plan/todo.py`)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from zrb.llm.capabilities.tool.plan import todo_manager, write_todos

_SRC = Path(__file__).resolve().parents[5] / "src"

# `/todo` and `TodoWrite` are both imported on a chat module's import path: a
# store that resolves the home directory at construction takes that import down
# on a host without one — a Windows runner passing no `USERPROFILE`, for one.
_NO_HOME_PROBE = """
import pathlib


def no_home(*args, **kwargs):
    raise RuntimeError("Could not determine home directory")


pathlib.Path.home = no_home
from zrb.llm.capabilities.tool.plan.todo import TodoManager, todo_manager

assert TodoManager() is todo_manager
assert todo_manager.get_todos("no-home") is None
print("ok")
"""


@pytest.fixture
def todo_dir(tmp_path):
    saved_dir, saved_todos = todo_manager.todo_dir, todo_manager.todos
    todo_manager.todos = {}
    yield tmp_path / "gone" / "todos"
    todo_manager.todo_dir, todo_manager.todos = saved_dir, saved_todos


def test_importing_the_store_does_not_resolve_the_home_directory():
    result = subprocess.run(
        [sys.executable, "-c", _NO_HOME_PROBE],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(_SRC)},
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_a_read_returns_no_todos_when_home_cannot_be_found(
    todo_dir, monkeypatch, no_home
):
    monkeypatch.setattr("pathlib.Path.home", no_home)
    todo_manager.todo_dir = None

    assert todo_manager.get_todos("no-home") is None


def test_a_read_returns_no_todos_when_the_directory_cannot_be_created(
    todo_dir, tmp_path, monkeypatch
):
    """A `.zrb` that is a file, or a disk with no room, must read as no
    checklist rather than fail `/todo` out of the turn."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".zrb").write_text("in the way", encoding="utf-8")
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    todo_manager.todo_dir = None

    assert todo_manager.get_todos("unwritable") is None


@pytest.mark.asyncio
async def test_a_write_answers_the_model_when_home_cannot_be_found(
    todo_dir, monkeypatch, no_home
):
    """`TodoWrite` raised `TodoStoreUnavailable` out of the tool and took the turn
    down, while the read path beside it already answered with None."""
    monkeypatch.setattr("pathlib.Path.home", no_home)
    todo_manager.todo_dir = None

    result = await write_todos([{"content": "Ship it"}], session="no-home-write")

    assert "could not be written" in result
    assert "0/1 done" not in result


@pytest.mark.asyncio
async def test_a_write_that_cannot_be_persisted_is_reported(todo_dir, tmp_path):
    """A disk that refuses the file must not read as a saved checklist."""
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("in the way", encoding="utf-8")
    todo_manager.todo_dir = blocker

    result = await write_todos([{"content": "Ship it"}], session="blocked")

    assert "could not be written" in result
    assert "0/1 done" not in result


def test_saving_creates_a_todo_directory_that_is_missing(todo_dir):
    """The directory can vanish after the manager was created, or be pointed at a
    new place; without it a save fails with only a printed warning."""
    todo_manager.todo_dir = todo_dir

    todo_manager.write_todos("session", [{"content": "ship it"}])

    saved = json.loads((todo_dir / "session.json").read_text(encoding="utf-8"))
    assert saved["todos"][0]["content"] == "ship it"


def test_a_saved_list_is_read_back_by_a_fresh_cache(todo_dir):
    todo_manager.todo_dir = todo_dir
    todo_manager.write_todos("session", [{"content": "ship it"}])
    todo_manager.todos = {}

    reloaded = todo_manager.get_todos("session")

    assert reloaded is not None
    assert reloaded["todos"][0]["content"] == "ship it"
