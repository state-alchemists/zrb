"""An approval-time check must not look inside what the sandbox protects.

The tool policies and argument formatters run before `sandbox_gate`, so each of
them is exercised here against a credential file under a writable root, and
against a worktree-relative path.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.messages import ToolCallPart

from zrb.llm.capabilities.sandbox import SandboxPolicy, sandbox_policy
from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
    replace_in_file_formatter,
)
from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
    write_file_formatter,
)
from zrb.llm.capabilities.tool_call.file_peek import (
    MAX_PEEK_FILE_BYTES,
    is_peek_blocked,
)
from zrb.llm.capabilities.tool_call.tool_policy.read_file_validation import (
    read_file_validation_policy,
)
from zrb.llm.capabilities.tool_call.tool_policy.replace_in_file_validation import (
    replace_in_file_validation_policy,
)
from zrb.llm.contracts.shared.ambient_state import active_worktree


class _UI:
    display = input = tools = property(lambda self: self)

    def append_to_output(self, text, end=""):
        pass


@pytest.fixture
def secret_under_writable_root(tmp_path):
    """A credential file inside a writable root, as `~` writable with `~/.aws`."""
    secrets = tmp_path / ".aws"
    secrets.mkdir()
    credentials = secrets / "credentials"
    credentials.write_text("aws_secret_access_key = hunter2")
    policy = SandboxPolicy(
        enabled=True,
        writable_paths=(str(tmp_path),),
        deny_read_paths=(str(secrets),),
    )
    with sandbox_policy(policy):
        yield credentials


def _call(tool_name, args):
    call = MagicMock()
    call.tool_name = tool_name
    call.args = args
    return call


def test_is_peek_blocked_is_false_without_a_sandbox(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("x")
    with sandbox_policy(SandboxPolicy(enabled=False)):
        assert is_peek_blocked(str(target), write=True) is False


def test_is_peek_blocked_covers_read_and_write(secret_under_writable_root, tmp_path):
    assert is_peek_blocked(str(secret_under_writable_root)) is True
    assert is_peek_blocked(str(secret_under_writable_root), write=True) is True
    assert is_peek_blocked(str(tmp_path / "plain.txt"), write=True) is False


def test_is_peek_blocked_write_flag_adds_the_write_check(tmp_path):
    inside = tmp_path / "inside"
    inside.mkdir()
    policy = SandboxPolicy(enabled=True, writable_paths=(str(inside),))
    outside = "/etc/zrb-peek-test.txt"  # nothing is read from it
    with sandbox_policy(policy):
        # Readable but not writable: only a call that writes is blocked.
        assert is_peek_blocked(outside) is False
        assert is_peek_blocked(outside, write=True) is True


@pytest.mark.asyncio
async def test_edit_validation_does_not_answer_for_a_protected_file(
    secret_under_writable_root,
):
    """Guessing `old_text` must not reveal whether a credential file holds it."""
    next_handler = AsyncMock(return_value="to-the-gate")
    for guess in ("hunter2", "never-in-the-file"):
        call = _call(
            "Edit",
            {
                "path": str(secret_under_writable_root),
                "old_text": guess,
                "new_text": "x",
            },
        )
        result = await replace_in_file_validation_policy(
            MagicMock(), call, next_handler
        )
        assert result == "to-the-gate"


@pytest.mark.asyncio
async def test_read_validation_does_not_answer_for_a_protected_path(
    secret_under_writable_root, tmp_path
):
    """`File not found` for a protected path would be an existence oracle."""
    next_handler = AsyncMock(return_value="to-the-gate")
    for name in (secret_under_writable_root, tmp_path / ".aws" / "missing"):
        call = _call("Read", {"path": str(name)})
        result = await read_file_validation_policy(MagicMock(), call, next_handler)
        assert result == "to-the-gate"


@pytest.mark.asyncio
async def test_read_validation_resolves_a_relative_path_in_the_active_worktree(
    tmp_path,
):
    (tmp_path / "notes.txt").write_text("hi")
    token = active_worktree.set(str(tmp_path))
    try:
        next_handler = AsyncMock(return_value="ok")
        call = _call("Read", {"path": "notes.txt"})
        result = await read_file_validation_policy(MagicMock(), call, next_handler)
    finally:
        active_worktree.reset(token)
    assert result == "ok"


@pytest.mark.asyncio
async def test_edit_validation_resolves_a_relative_path_in_the_active_worktree(
    tmp_path,
):
    (tmp_path / "notes.txt").write_text("hello world")
    token = active_worktree.set(str(tmp_path))
    try:
        next_handler = AsyncMock(return_value="ok")
        call = _call(
            "Edit", {"path": "notes.txt", "old_text": "hello", "new_text": "bye"}
        )
        result = await replace_in_file_validation_policy(
            MagicMock(), call, next_handler
        )
    finally:
        active_worktree.reset(token)
    assert result == "ok"


@pytest.mark.asyncio
async def test_edit_validation_refuses_a_directory_and_an_oversized_file(tmp_path):
    from pydantic_ai import ToolDenied

    big = tmp_path / "big.txt"
    big.write_bytes(b"a" * (MAX_PEEK_FILE_BYTES + 1))
    for target in (tmp_path, big):
        call = _call("Edit", {"path": str(target), "old_text": "a", "new_text": "b"})
        result = await replace_in_file_validation_policy(MagicMock(), call, AsyncMock())
        assert isinstance(result, ToolDenied)
        assert "Error reading file" in result.message


@pytest.mark.asyncio
async def test_edit_formatter_shows_no_diff_for_a_protected_file(
    secret_under_writable_root,
):
    call = ToolCallPart(
        tool_name="Edit",
        args=json.dumps(
            {
                "path": str(secret_under_writable_root),
                "old_text": "hunter2",
                "new_text": "x",
            }
        ),
    )
    assert await replace_in_file_formatter(_UI(), call, "") is None


@pytest.mark.asyncio
async def test_write_formatter_shows_no_diff_for_a_protected_file(
    secret_under_writable_root,
):
    call = ToolCallPart(
        tool_name="Write",
        args=json.dumps(
            {"path": str(secret_under_writable_root), "content": "replaced"}
        ),
    )
    assert await write_file_formatter(_UI(), call, "") is None


@pytest.mark.asyncio
async def test_formatters_still_diff_an_ordinary_file_in_the_worktree(tmp_path):
    (tmp_path / "plain.txt").write_text("alpha\n")
    token = active_worktree.set(str(tmp_path))
    try:
        edit = await replace_in_file_formatter(
            _UI(),
            ToolCallPart(
                tool_name="Edit",
                args=json.dumps(
                    {"path": "plain.txt", "old_text": "alpha", "new_text": "beta"}
                ),
            ),
            "",
        )
        write = await write_file_formatter(
            _UI(),
            ToolCallPart(
                tool_name="Write",
                args=json.dumps({"path": "plain.txt", "content": "beta\n"}),
            ),
            "",
        )
    finally:
        active_worktree.reset(token)
    assert edit is not None and "beta" in edit
    assert write is not None and "beta" in write


@pytest.mark.asyncio
async def test_formatters_skip_the_diff_of_an_oversized_file(tmp_path):
    big = tmp_path / "big.txt"
    big.write_bytes(b"a" * (MAX_PEEK_FILE_BYTES + 1))
    edit = await replace_in_file_formatter(
        _UI(),
        ToolCallPart(
            tool_name="Edit",
            args=json.dumps({"path": str(big), "old_text": "a", "new_text": "b"}),
        ),
        "",
    )
    assert edit is None
