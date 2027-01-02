import os
import shutil
import subprocess
from unittest.mock import patch

import pytest

from zrb.llm.presentation.ui.default.app.completion.caches import (
    walk_recursive_files,
)

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _touch(root, *names):
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """A repository with tracked, untracked, ignored and hidden files."""
    _git(tmp_path, "init", "-q")
    _touch(tmp_path, ".gitignore")
    (tmp_path / ".gitignore").write_text("htmlcov/\n*.log\n")
    _touch(
        tmp_path,
        "src/app.py",
        "src/pkg/util.py",
        "htmlcov/index.html",
        "debug.log",
        ".github/ci.yml",
        "node_modules/dep/index.js",
        "notes.md",
    )
    _git(tmp_path, "add", "src", ".github", ".gitignore")
    return tmp_path


@needs_git
def test_lists_what_git_does_not_ignore(repo):
    files = walk_recursive_files(str(repo), 100, {})

    assert set(files) == {
        "src" + os.sep,
        os.path.join("src", "pkg") + os.sep,
        os.path.join("src", "app.py"),
        os.path.join("src", "pkg", "util.py"),
        "notes.md",  # untracked, not ignored
    }


@needs_git
def test_lists_directories_before_files(repo):
    files = walk_recursive_files(str(repo), 100, {})

    assert files.index("src" + os.sep) < files.index(os.path.join("src", "app.py"))


@needs_git
def test_lists_hidden_paths_inside_a_hidden_directory(repo):
    files = walk_recursive_files(str(repo / ".github"), 100, {})

    assert files == ["ci.yml"]


@needs_git
def test_leaves_out_a_tracked_file_deleted_from_the_tree(repo):
    (repo / "src" / "app.py").unlink()

    files = walk_recursive_files(str(repo), 100, {})

    assert os.path.join("src", "app.py") not in files
    assert os.path.join("src", "pkg", "util.py") in files


@needs_git
def test_lists_a_submodule_as_a_directory(repo):
    module = repo / "mod"
    module.mkdir()
    _touch(module, "inner.py")
    _git(module, "init", "-q")
    _git(module, "add", "inner.py")
    _git(
        module,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-q",
        "-m",
        "init",
    )
    _git(repo, "add", "mod")

    files = walk_recursive_files(str(repo), 100, {})

    assert "mod" + os.sep in files
    assert "mod" not in files


@needs_git
def test_stops_at_the_limit(repo):
    assert len(walk_recursive_files(str(repo), 2, {})) == 2


@needs_git
def test_lists_only_below_the_given_directory(repo):
    files = walk_recursive_files(str(repo / "src"), 100, {})

    assert set(files) == {"pkg" + os.sep, "app.py", os.path.join("pkg", "util.py")}


def test_walks_a_directory_outside_a_repository(tmp_path):
    _touch(tmp_path, "a/b.txt", "venv/skipped.txt", ".hidden")

    files = walk_recursive_files(str(tmp_path), 100, {})

    assert set(files) == {"a" + os.sep, os.path.join("a", "b.txt")}


def test_walks_when_git_is_missing(tmp_path):
    _touch(tmp_path, "a.txt")

    with patch("subprocess.run", side_effect=FileNotFoundError("git")):
        files = walk_recursive_files(str(tmp_path), 100, {})

    assert files == ["a.txt"]


def test_walks_when_git_times_out(tmp_path):
    _touch(tmp_path, "a.txt")
    timeout = subprocess.TimeoutExpired(cmd="git", timeout=5)

    with patch("subprocess.run", side_effect=timeout):
        files = walk_recursive_files(str(tmp_path), 100, {})

    assert files == ["a.txt"]


def test_reads_git_paths_as_file_names_whatever_the_locale_is(tmp_path):
    """Git writes UTF-8, so its output must be decoded as file names, not by the
    locale codec `text=True` would pick.

    On a machine whose locale is not UTF-8 a mangled name fails the on-disk
    check and drops out of completion unseen. The suite cannot make such a
    locale, so this pins the contract: git's bytes reach the listing as bytes.
    """
    _touch(tmp_path, "café.txt")
    listed = "café.txt\0".encode("utf-8")
    fake = subprocess.CompletedProcess(args=["git"], returncode=0, stdout=listed)

    with patch("subprocess.run", return_value=fake):
        files = walk_recursive_files(str(tmp_path), 100, {})

    assert files == ["café.txt"]


def test_serves_the_cached_listing_within_the_ttl(tmp_path):
    cache = {}
    _touch(tmp_path, "a.txt")
    first = walk_recursive_files(str(tmp_path), 100, cache)
    _touch(tmp_path, "b.txt")

    assert walk_recursive_files(str(tmp_path), 100, cache) is first
