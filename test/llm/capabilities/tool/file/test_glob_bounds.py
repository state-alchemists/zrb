"""`Glob` walks a bounded tree: excluded directories, symlink loops, size, time."""

import os
from unittest.mock import patch

from zrb.llm.capabilities.tool.file import glob_files
from zrb.llm.capabilities.tool.file import listing as listing_mod


def test_an_excluded_directory_is_not_walked(tmp_path):
    (tmp_path / "keep.py").write_text("x")
    heavy = tmp_path / "node_modules" / "pkg"
    heavy.mkdir(parents=True)
    (heavy / "dep.py").write_text("x")
    visited: list[str] = []
    real_walk = os.walk

    def spy_walk(*args, **kwargs):
        for root, dirs, files in real_walk(*args, **kwargs):
            visited.append(root)
            yield root, dirs, files

    with patch.object(listing_mod.os, "walk", spy_walk):
        result = glob_files("**/*.py", path=str(tmp_path))

    assert result["files"] == ["keep.py"]
    assert not any("node_modules" in root for root in visited)


def test_a_symlink_loop_terminates(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "one.py").write_text("x")
    (tmp_path / "a" / "loop").symlink_to(tmp_path, target_is_directory=True)

    result = glob_files("**/*.py", path=str(tmp_path))

    assert result["files"] == [os.path.join("a", "one.py")]


def test_two_directories_that_link_to_each_other_do_not_loop(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "x.py").write_text("x")
    (tmp_path / "b" / "y.py").write_text("x")
    (tmp_path / "a" / "link").symlink_to(tmp_path / "b", target_is_directory=True)
    (tmp_path / "b" / "link").symlink_to(tmp_path / "a", target_is_directory=True)

    result = glob_files("**/*.py", path=str(tmp_path))

    assert "warning" not in result
    # Each real file is found, once through each way in, and no path runs
    # through a link twice.
    assert {"a/x.py", "b/y.py"} <= set(result["files"])
    assert not [f for f in result["files"] if f.count("link") > 1]
    assert len(result["files"]) <= 4


def test_a_link_to_a_directory_that_is_not_an_ancestor_is_still_followed(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "z.py").write_text("x")
    (tmp_path / "alias").symlink_to(tmp_path / "real", target_is_directory=True)

    result = glob_files("**/*.py", path=str(tmp_path))

    assert "alias/z.py" in result["files"] and "real/z.py" in result["files"]


def test_a_wildcard_free_depth_limit_keeps_the_walk_shallow(tmp_path):
    (tmp_path / "top.py").write_text("x")
    deep = tmp_path / "d1" / "d2"
    deep.mkdir(parents=True)
    (deep / "deep.py").write_text("x")
    visited: list[str] = []
    real_walk = os.walk

    def spy_walk(*args, **kwargs):
        for root, dirs, files in real_walk(*args, **kwargs):
            visited.append(root)
            yield root, dirs, files

    with patch.object(listing_mod.os, "walk", spy_walk):
        result = glob_files("*.py", path=str(tmp_path))

    assert result["files"] == ["top.py"]
    assert visited == [str(tmp_path)]


def test_a_walk_past_the_entry_limit_stops_with_a_warning(tmp_path):
    for i in range(10):
        (tmp_path / f"f{i}.py").write_text("x")

    with patch.object(listing_mod, "MAX_GLOB_ENTRIES", 3):
        result = glob_files("**/*.py", path=str(tmp_path))

    assert len(result["files"]) == 3
    assert "entry limit" in str(result["warning"])


def test_a_walk_past_the_deadline_stops_with_a_warning(tmp_path):
    (tmp_path / "a.py").write_text("x")
    clock = iter([0.0] + [10_000.0] * 20)

    with patch.object(listing_mod.time, "monotonic", side_effect=lambda: next(clock)):
        result = glob_files("**/*.py", path=str(tmp_path))

    assert "timed out" in str(result["warning"])


def test_glob_semantics_are_unchanged_for_common_patterns(tmp_path):
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "a.py").write_text("x")
    (tmp_path / "src" / "pkg" / "b.py").write_text("x")
    (tmp_path / "src" / "pkg" / "c.txt").write_text("x")
    (tmp_path / "top.py").write_text("x")

    assert glob_files("src/**/*.py", path=str(tmp_path))["files"] == [
        os.path.join("src", "a.py"),
        os.path.join("src", "pkg", "b.py"),
    ]
    assert glob_files("**/*.py", path=str(tmp_path))["files"] == [
        os.path.join("src", "a.py"),
        os.path.join("src", "pkg", "b.py"),
        "top.py",
    ]
    assert glob_files("src/*/*.py", path=str(tmp_path))["files"] == [
        os.path.join("src", "pkg", "b.py")
    ]
    assert glob_files("src/a.py", path=str(tmp_path))["files"] == [
        os.path.join("src", "a.py")
    ]
