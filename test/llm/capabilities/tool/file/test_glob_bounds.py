"""`Glob` walks a bounded tree: excluded directories, symlink loops, size, time."""

import glob
import os
from unittest.mock import patch

import pytest

from zrb.llm.capabilities.tool.file import glob_files
from zrb.llm.capabilities.tool.file import glob_walk as glob_walk_mod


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

    with patch.object(glob_walk_mod.os, "walk", spy_walk):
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

    files = [f.replace(os.sep, "/") for f in result["files"]]
    assert "warning" not in result
    # Each real file is found, once through each way in, and no path runs
    # through a link twice.
    assert {"a/x.py", "b/y.py"} <= set(files)
    assert not [f for f in files if f.count("link") > 1]
    assert len(files) <= 4


def test_a_link_to_a_directory_that_is_not_an_ancestor_is_still_followed(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "z.py").write_text("x")
    (tmp_path / "alias").symlink_to(tmp_path / "real", target_is_directory=True)

    result = glob_files("**/*.py", path=str(tmp_path))

    files = [f.replace(os.sep, "/") for f in result["files"]]
    assert "alias/z.py" in files and "real/z.py" in files


def test_a_leading_wildcard_keeps_the_walk_out_of_unrelated_directories(tmp_path):
    unrelated = tmp_path / "aaa"
    unrelated.mkdir()
    (unrelated / "foo.py").write_text("x")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "foo.py").write_text("x")
    visited: list[str] = []
    real_walk = os.walk

    def spy_walk(*args, **kwargs):
        for root, dirs, files in real_walk(*args, **kwargs):
            visited.append(os.path.basename(root))
            yield root, dirs, files

    with patch.object(glob_walk_mod.os, "walk", spy_walk):
        result = glob_files("s*/foo.py", path=str(tmp_path))

    assert result["files"] == [os.path.join("src", "foo.py")]
    assert "aaa" not in visited


def test_the_entry_limit_of_an_unrelated_directory_does_not_hide_the_match(tmp_path):
    crowded = tmp_path / "aaa"
    crowded.mkdir()
    for i in range(20):
        (crowded / f"f{i}.txt").write_text("x")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "foo.py").write_text("x")

    with patch.object(glob_walk_mod, "MAX_GLOB_ENTRIES", 5):
        result = glob_files("s*/foo.py", path=str(tmp_path))

    assert result["files"] == [os.path.join("src", "foo.py")]
    assert "warning" not in result


def test_a_double_star_pattern_still_walks_every_directory(tmp_path):
    (tmp_path / "aaa" / "deep").mkdir(parents=True)
    (tmp_path / "aaa" / "deep" / "foo.py").write_text("x")

    result = glob_files("**/foo.py", path=str(tmp_path))

    assert result["files"] == [os.path.join("aaa", "deep", "foo.py")]


def test_a_pattern_segment_with_a_literal_prefix_is_followed_into_it(tmp_path):
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "sub" / "m.py").write_text("x")
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "m.py").write_text("x")

    result = glob_files("pkg/*/m.py", path=str(tmp_path))

    assert result["files"] == [os.path.join("pkg", "sub", "m.py")]


def test_a_trailing_double_star_reaches_every_depth(tmp_path):
    (tmp_path / "top.txt").write_text("x")
    (tmp_path / "sub" / "deeper").mkdir(parents=True)
    (tmp_path / "sub" / "nested.txt").write_text("x")
    (tmp_path / "sub" / "deeper" / "bottom.txt").write_text("x")

    everything = glob_files("**", path=str(tmp_path))
    under_sub = glob_files("sub/**", path=str(tmp_path))

    assert set(everything["files"]) == {
        "top.txt",
        os.path.join("sub", "nested.txt"),
        os.path.join("sub", "deeper", "bottom.txt"),
    }
    assert set(under_sub["files"]) == {
        os.path.join("sub", "nested.txt"),
        os.path.join("sub", "deeper", "bottom.txt"),
    }


@pytest.mark.parametrize(
    "pattern",
    [
        "**",
        "*",
        "*/*",
        "*/**",
        "**/*",
        "**/*.py",
        "s*/foo.py",
        "src/**",
        "src/**/*.py",
        "src/*/*.py",
        "**/b/*.txt",
        "a/**/z.py",
        "a/*/z.py",
        "?rc/*.py",
        "[sa]*/**/*.py",
        "**/deep/**",
    ],
)
def test_pruned_glob_returns_what_the_standard_glob_returns(tmp_path, pattern):
    for rel in (
        "top.py",
        "top.txt",
        "src/foo.py",
        "src/bar.txt",
        "src/pkg/mod.py",
        "src/pkg/deep/x.py",
        "aaa/foo.py",
        "aaa/b/c.txt",
        "a/m/z.py",
        "a/m/n/z.py",
        "x/b/one.txt",
        "x/y/b/two.txt",
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")

    expected = {
        match
        for match in glob.glob(pattern, root_dir=str(tmp_path), recursive=True)
        if (tmp_path / match).is_file()
    }

    result = glob_files(pattern, path=str(tmp_path))

    assert set(result.get("files", [])) == expected, pattern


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

    with patch.object(glob_walk_mod.os, "walk", spy_walk):
        result = glob_files("*.py", path=str(tmp_path))

    assert result["files"] == ["top.py"]
    assert visited == [str(tmp_path)]


def test_a_walk_past_the_entry_limit_stops_with_a_warning(tmp_path):
    for i in range(10):
        (tmp_path / f"f{i}.py").write_text("x")

    with patch.object(glob_walk_mod, "MAX_GLOB_ENTRIES", 3):
        result = glob_files("**/*.py", path=str(tmp_path))

    assert len(result["files"]) == 3
    assert "entry limit" in str(result["warning"])


def test_a_walk_past_the_deadline_stops_with_a_warning(tmp_path):
    (tmp_path / "a.py").write_text("x")
    clock = iter([0.0] + [10_000.0] * 20)

    with patch.object(glob_walk_mod.time, "monotonic", side_effect=lambda: next(clock)):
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
