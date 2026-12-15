"""The recovery hint a file tool gives names the tool and the path that fit."""

import os

from zrb.llm.capabilities.tool.file import remove_file
from zrb.llm.capabilities.tool.file.search import search_files


def test_search_in_a_missing_relative_path_warns_about_the_current_directory():
    result = search_files("needle", path="no-such-dir-zrb/sub")
    assert "relative path resolves against the current directory" in result["error"]


def test_search_in_a_missing_absolute_path_names_the_nearest_existing_parent(tmp_path):
    missing = tmp_path / "gone" / "deeper"
    result = search_files("needle", path=str(missing))
    assert "relative path" not in result["error"]
    assert f"nearest directory that exists is {tmp_path}" in result["error"]


def test_rm_guard_names_the_listing_tool_that_exists(tmp_path):
    target = tmp_path / "unseen.txt"
    target.write_text("x")
    file_error = remove_file(str(target))
    dir_error = remove_file(str(tmp_path), recursive=True)
    assert "LS/Glob" in file_error
    assert "LS or Glob" in dir_error
    assert os.path.exists(target)
    assert "List" not in file_error and "List" not in dir_error
