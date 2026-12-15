"""RM accepts a temp-directory path a Shell command of this run named."""

import os
import shutil
import tempfile

import pytest

from zrb.llm.capabilities.tool.file.observation import (
    clear_observed,
    is_named_temp_path,
    record_named_temp_paths,
)
from zrb.llm.capabilities.tool.file.rm import remove_file
from zrb.llm.capabilities.tool.shell import run_shell_command


@pytest.fixture(autouse=True)
def _reset_observed_state():
    clear_observed()
    yield
    clear_observed()


@pytest.fixture
def scratch_path():
    """A path in the temp directory that nothing has created yet."""
    fd, path = tempfile.mkstemp(prefix="zrb-rm-scratch-")
    os.close(fd)
    os.remove(path)
    yield path
    if os.path.lexists(path):
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.remove(path)


@pytest.mark.skipif(os.name != "posix", reason="writes through a POSIX shell")
@pytest.mark.asyncio
async def test_a_file_a_shell_command_wrote_is_removed_unlisted(scratch_path):
    await run_shell_command(f"echo data > {scratch_path}")
    assert os.path.exists(scratch_path)
    assert "Removed" in remove_file(scratch_path)
    assert not os.path.exists(scratch_path)


def test_a_file_in_the_temp_dir_that_nothing_named_is_still_guarded(scratch_path):
    """Another process's file in the shared temp dir is not this run's scratch."""
    open(scratch_path, "w").close()
    assert "has not been read or listed" in remove_file(scratch_path)
    assert os.path.exists(scratch_path)


def test_naming_one_path_does_not_unlock_its_neighbours(scratch_path):
    other = scratch_path + ".other"
    open(scratch_path, "w").close()
    open(other, "w").close()
    try:
        record_named_temp_paths(f"cp x {scratch_path}")
        assert "Removed" in remove_file(scratch_path)
        assert "has not been read or listed" in remove_file(other)
    finally:
        if os.path.exists(other):
            os.remove(other)


@pytest.mark.skipif(os.name != "posix", reason="writes through a POSIX shell")
@pytest.mark.asyncio
async def test_a_path_a_command_only_prints_is_not_named(scratch_path):
    """Output can carry text the agent did not choose, so it proves nothing."""
    open(scratch_path, "w").close()
    head, tail = scratch_path[:8], scratch_path[8:]
    # The path is never spelled out in the command, only assembled and printed.
    result = await run_shell_command(f'a={head}; b={tail}; echo "$a$b"')
    assert scratch_path in result
    assert "has not been read or listed" in remove_file(scratch_path)
    assert os.path.exists(scratch_path)


def test_a_named_directory_still_needs_a_listing(scratch_path):
    os.mkdir(scratch_path)
    record_named_temp_paths(f"mkdir {scratch_path}")
    assert "has not been read or listed" in remove_file(scratch_path)
    assert "has not been listed" in remove_file(scratch_path, recursive=True)
    assert os.path.isdir(scratch_path)


def test_a_named_symlink_removes_only_the_link(scratch_path, tmp_path):
    target = tmp_path / "keep"
    target.mkdir()
    (target / "inside.txt").write_text("keep")
    os.symlink(target, scratch_path)
    record_named_temp_paths(f"ln -s {target} {scratch_path}")
    assert "Removed" in remove_file(scratch_path)
    assert not os.path.lexists(scratch_path)
    assert (target / "inside.txt").read_text() == "keep"


def test_a_path_outside_the_temp_dir_is_never_recorded():
    record_named_temp_paths("cat /etc/hosts && ls /usr/bin")
    assert not is_named_temp_path("/etc/hosts")
    assert not is_named_temp_path("/usr/bin")


def test_a_dotdot_path_that_leaves_the_temp_dir_is_not_recorded():
    root = tempfile.gettempdir()
    record_named_temp_paths(f"cat {root}/../etc/hosts; rm {root}/../../etc/hosts")
    assert not is_named_temp_path("/etc/hosts")
    assert not is_named_temp_path(os.path.normpath(f"{root}/../etc/hosts"))


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX symlinks")
def test_a_path_through_a_temp_symlink_to_elsewhere_is_not_recorded(scratch_path):
    os.symlink("/", scratch_path)
    record_named_temp_paths(f"cat {scratch_path}/etc/hosts")
    assert not is_named_temp_path("/etc/hosts")
    assert not is_named_temp_path(f"{scratch_path}/etc/hosts")


def test_the_temp_dir_itself_is_not_recorded():
    record_named_temp_paths(f"ls {tempfile.gettempdir()}/")
    assert not is_named_temp_path(tempfile.gettempdir())


@pytest.mark.parametrize("quote", ["'", '"'])
def test_a_quoted_path_with_a_space_is_recorded_whole(quote):
    spaced = os.path.join(tempfile.gettempdir(), "zrb rm scratch with space.txt")
    open(spaced, "w").close()
    try:
        record_named_temp_paths(f"echo data > {quote}{spaced}{quote}")
        assert "Removed" in remove_file(spaced)
    finally:
        if os.path.exists(spaced):
            os.remove(spaced)


@pytest.mark.skipif(
    os.name != "posix", reason="backslash escapes a space in POSIX only"
)
def test_a_backslash_escaped_space_is_recorded_whole():
    spaced = os.path.join(tempfile.gettempdir(), "zrb rm escaped space.txt")
    open(spaced, "w").close()
    try:
        record_named_temp_paths("echo data > " + spaced.replace(" ", "\\ "))
        assert "Removed" in remove_file(spaced)
    finally:
        if os.path.exists(spaced):
            os.remove(spaced)


def test_a_space_does_not_widen_a_bare_path_to_its_neighbour(scratch_path):
    other = os.path.join(tempfile.gettempdir(), "zrb-rm-unnamed-neighbour")
    open(other, "w").close()
    try:
        record_named_temp_paths(f"cp {scratch_path} {other}x")
        assert "has not been read or listed" in remove_file(other)
    finally:
        os.remove(other)


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX symlinks")
def test_a_parent_link_swapped_after_naming_does_not_redirect_the_removal(
    tmp_path,
):
    """The recorded key is the file's resolved home; a new home is a new file."""
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "victim").write_text("named")
    (second / "victim").write_text("never named")
    link = tmp_path / "link"
    os.symlink(first, link)
    record_named_temp_paths(f"cat {link}/victim")
    os.remove(link)
    os.symlink(second, link)
    assert "has not been read or listed" in remove_file(f"{link}/victim")
    assert (second / "victim").read_text() == "never named"
    assert (first / "victim").exists()


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX symlinks")
def test_a_file_behind_a_symlinked_parent_is_removed_in_the_real_directory(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "victim").write_text("named")
    link = tmp_path / "link"
    os.symlink(real, link)
    record_named_temp_paths(f"cat {link}/victim")
    assert "Removed" in remove_file(f"{link}/victim")
    assert not (real / "victim").exists()
