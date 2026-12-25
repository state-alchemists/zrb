"""Write overwrites a temp file the run's own Shell command created, and no other."""

import asyncio
import os
import tempfile

import pytest

from zrb.llm.capabilities.tool.file import write_file
from zrb.llm.capabilities.tool.file.observation import (
    clear_observed,
    is_created_temp_path,
    promote_created_temp_paths,
    record_named_temp_paths,
)
from zrb.llm.capabilities.tool.shell import run_shell_command
from zrb.llm.capabilities.tool.shell.background.registry import (
    get_shell_background_registry,
)


@pytest.fixture(autouse=True)
def _reset_observed_state():
    clear_observed()
    yield
    clear_observed()


@pytest.fixture
def scratch_path():
    """A path in the temp directory that nothing has created yet."""
    fd, path = tempfile.mkstemp(prefix="zrb-write-scratch-")
    os.close(fd)
    os.remove(path)
    yield path
    if os.path.lexists(path):
        os.remove(path)


def _write(path: str, content: str) -> str:
    return asyncio.run(write_file(path, content, purpose="test"))


@pytest.mark.skipif(os.name != "posix", reason="writes through a POSIX shell")
def test_a_file_a_shell_command_created_is_overwritten_unread(scratch_path):
    asyncio.run(run_shell_command(f"echo draft > {scratch_path}"))
    assert "Successfully wrote" in _write(scratch_path, "final\n")
    with open(scratch_path) as f:
        assert f.read() == "final\n"


@pytest.mark.skipif(os.name != "posix", reason="writes through a POSIX shell")
def test_a_created_file_a_later_shell_command_changed_is_still_ours(scratch_path):
    asyncio.run(run_shell_command(f"echo one > {scratch_path}"))
    assert "Successfully wrote" in _write(scratch_path, "two\n")
    asyncio.run(run_shell_command(f"echo three >> {scratch_path}"))
    assert "Successfully wrote" in _write(scratch_path, "four\n")


def test_a_file_that_existed_when_a_command_named_it_stays_guarded(scratch_path):
    with open(scratch_path, "w") as f:
        f.write("someone else's\n")
    record_named_temp_paths(f"cat {scratch_path}")
    assert not is_created_temp_path(scratch_path)
    assert "has not been read" in _write(scratch_path, "mine\n")
    with open(scratch_path) as f:
        assert f.read() == "someone else's\n"


def test_naming_a_file_again_does_not_promote_it(scratch_path):
    with open(scratch_path, "w") as f:
        f.write("theirs\n")
    record_named_temp_paths(f"ls {scratch_path}")
    record_named_temp_paths(f"wc -l {scratch_path}")
    assert "has not been read" in _write(scratch_path, "mine\n")


def test_a_path_nothing_named_stays_guarded(scratch_path):
    with open(scratch_path, "w") as f:
        f.write("theirs\n")
    assert "has not been read" in _write(scratch_path, "mine\n")


def test_a_symlink_a_command_made_is_not_ours_to_overwrite(scratch_path, tmp_path):
    target = tmp_path / "precious.txt"
    target.write_text("keep me\n")
    record_named_temp_paths(f"ln -s {target} {scratch_path}")
    os.symlink(target, scratch_path)
    assert not is_created_temp_path(scratch_path)
    assert "has not been read" in _write(scratch_path, "gone\n")
    assert target.read_text() == "keep me\n"


def test_a_hard_link_a_command_made_is_not_ours_to_overwrite(scratch_path, tmp_path):
    target = tmp_path / "precious.txt"
    target.write_text("keep me\n")
    record_named_temp_paths(f"ln {target} {scratch_path}")
    os.link(target, scratch_path)
    assert not is_created_temp_path(scratch_path)
    assert "has not been read" in _write(scratch_path, "gone\n")
    assert target.read_text() == "keep me\n"


def test_a_created_file_that_is_binary_is_still_refused(scratch_path):
    record_named_temp_paths(f"head -c 8 /dev/urandom > {scratch_path}")
    with open(scratch_path, "wb") as f:
        f.write(b"\xff\xfe\x00\x80")
    assert "binary" in _write(scratch_path, "text\n")


def test_a_non_temp_path_is_never_created(tmp_path):
    record_named_temp_paths("echo hi > /etc/zrb-never-exists-xyz")
    assert not is_created_temp_path("/etc/zrb-never-exists-xyz")


def test_a_path_a_command_only_named_is_not_ours_when_someone_else_creates_it(
    scratch_path,
):
    candidates = record_named_temp_paths(f"test -e {scratch_path}")
    promote_created_temp_paths(candidates)  # the command made nothing
    with open(scratch_path, "w") as f:
        f.write("another process\n")
    assert not is_created_temp_path(scratch_path)
    assert "has not been read" in _write(scratch_path, "mine\n")
    with open(scratch_path) as f:
        assert f.read() == "another process\n"


def test_a_file_the_command_created_is_ours_once_the_command_finished(scratch_path):
    candidates = record_named_temp_paths(f"echo hi > {scratch_path}")
    with open(scratch_path, "w") as f:
        f.write("hi\n")
    promote_created_temp_paths(candidates)
    assert is_created_temp_path(scratch_path)
    assert "Successfully wrote" in _write(scratch_path, "mine\n")


def test_a_created_file_changed_after_the_command_needs_a_read(scratch_path):
    candidates = record_named_temp_paths(f"echo hi > {scratch_path}")
    with open(scratch_path, "w") as f:
        f.write("hi\n")
    promote_created_temp_paths(candidates)
    with open(scratch_path, "w") as f:
        f.write("an external writer changed this\n")
    assert not is_created_temp_path(scratch_path)
    assert "has not been read" in _write(scratch_path, "mine\n")


def test_a_created_file_replaced_after_the_command_needs_a_read(scratch_path):
    candidates = record_named_temp_paths(f"echo hi > {scratch_path}")
    with open(scratch_path, "w") as f:
        f.write("hi\n")
    promote_created_temp_paths(candidates)
    os.remove(scratch_path)
    with open(scratch_path, "w") as f:
        f.write("hi\n")  # same size, new inode
    assert "has not been read" in _write(scratch_path, "mine\n")


async def _run_then_reap(command: str, **kwargs) -> None:
    """Run *command*, then end what it left running, inside one event loop."""
    try:
        await run_shell_command(command, **kwargs)
    finally:
        await get_shell_background_registry().cancel_all()


@pytest.mark.skipif(os.name != "posix", reason="writes through a POSIX shell")
def test_a_command_moved_to_the_background_does_not_own_its_file(scratch_path):
    command = f"echo first > {scratch_path}; sleep 30; echo second > {scratch_path}"

    async def scenario() -> bool:
        try:
            await run_shell_command(command, timeout=1)
            return is_created_temp_path(scratch_path)
        finally:
            await get_shell_background_registry().cancel_all()

    assert asyncio.run(scenario()) is False
    assert os.path.exists(scratch_path)


@pytest.mark.skipif(os.name != "posix", reason="writes through a POSIX shell")
def test_a_command_that_leaves_a_process_running_does_not_own_its_file(
    scratch_path,
):
    command = f"echo first > {scratch_path}; (sleep 30; echo x > {scratch_path}) &"
    try:
        asyncio.run(_run_then_reap(command))
        assert os.path.exists(scratch_path)
        assert not is_created_temp_path(scratch_path)
    finally:
        os.system(f"pkill -f 'echo x > {scratch_path}'")


@pytest.mark.skipif(os.name != "posix", reason="writes through a POSIX shell")
def test_naming_a_created_file_after_someone_changed_it_does_not_adopt_it(
    scratch_path,
):
    asyncio.run(run_shell_command(f"echo one > {scratch_path}"))
    with open(scratch_path, "a") as f:
        f.write("someone else\n")
    asyncio.run(run_shell_command(f"cat {scratch_path}"))

    assert not is_created_temp_path(scratch_path)
    assert "has not been read" in _write(scratch_path, "final\n")
