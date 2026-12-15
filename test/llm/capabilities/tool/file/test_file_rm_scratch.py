"""RM does not ask for a listing before it removes a scratch file in the temp dir."""

import os
import shutil
import tempfile

import pytest

from zrb.llm.capabilities.tool.file.observation import clear_observed
from zrb.llm.capabilities.tool.file.rm import remove_file


@pytest.fixture(autouse=True)
def _reset_observed_state():
    clear_observed()
    yield
    clear_observed()


def test_a_scratch_file_in_the_temp_dir_is_removed_unlisted():
    fd, path = tempfile.mkstemp(prefix="zrb-rm-scratch-")
    os.close(fd)
    try:
        assert "Removed" in remove_file(path)
        assert not os.path.exists(path)
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_a_directory_in_the_temp_dir_still_needs_a_listing():
    path = tempfile.mkdtemp(prefix="zrb-rm-scratch-")
    try:
        assert "has not been read or listed" in remove_file(path)
        assert "has not been listed" in remove_file(path, recursive=True)
        assert os.path.isdir(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


def test_a_file_below_the_temp_dir_still_needs_a_listing(tmp_path):
    target = tmp_path / "nested.txt"
    target.write_text("keep")
    assert "has not been read or listed" in remove_file(str(target))
    assert target.exists()


def test_a_scratch_symlink_removes_only_the_link(tmp_path):
    target = tmp_path / "precious.txt"
    target.write_text("keep")
    fd, link = tempfile.mkstemp(prefix="zrb-rm-scratch-")
    os.close(fd)
    os.remove(link)
    os.symlink(target, link)
    try:
        assert "Removed" in remove_file(link)
        assert not os.path.lexists(link)
        assert target.read_text() == "keep"
    finally:
        if os.path.lexists(link):
            os.remove(link)


def test_a_symlink_elsewhere_pointing_into_the_temp_dir_still_needs_a_listing(
    tmp_path,
):
    fd, scratch = tempfile.mkstemp(prefix="zrb-rm-scratch-")
    os.close(fd)
    link = tmp_path / "link.txt"
    os.symlink(scratch, link)
    try:
        assert "has not been read or listed" in remove_file(str(link))
        assert os.path.lexists(link)
    finally:
        os.remove(scratch)
