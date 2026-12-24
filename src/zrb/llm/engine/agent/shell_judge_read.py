"""What the shell judge may read: a script a command runs, nothing else (ADR-0062)."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

# What the judge may open: a script a command runs, and the manifest that names
# its tasks. It may not open a configuration file — `config.json`,
# `settings.yaml`, `docker-compose.yml` and `.git/config` are where a credential
# most often sits, and their names carry no mark that says so. An allow-list
# rather than a deny-list, because a name this list does not know fails toward
# one more prompt, and a name a deny-list misses fails toward one leak.
_SCRIPT_SUFFIXES = (
    ".sh",
    ".bash",
    ".zsh",
    ".fish",
    ".ksh",
    ".py",
    ".rb",
    ".pl",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".php",
    ".lua",
    ".ps1",
    ".bat",
    ".cmd",
    ".mk",
)
_SCRIPT_NAMES = frozenset(
    {
        "makefile",
        "gnumakefile",
        "dockerfile",
        "containerfile",
        "justfile",
        "rakefile",
        "gemfile",
        "package.json",
        "pyproject.toml",
        "cargo.toml",
        "go.mod",
        "build.gradle",
        "settings.gradle",
        "pom.xml",
    }
)


def create_judge_read_tool(directory: str) -> "Callable[..., Awaitable[object]]":
    """A `Read` that opens the script a command runs, and nothing else.

    Three deterministic rules, since the prompt is not a boundary. The path must
    resolve inside *directory*; the sandbox's deny-read roots must allow it; and
    its name must be one a command runs. None is a guess about what the command
    needs: a judge that cannot read a script answers `caution`, which asks — and
    a judge that reads `config.json` has put a credential into a model request
    for nothing, whichever way the verdict goes.

    `realpath` both before and after the join, so a symlink out of the directory
    is answered the same way a `../` is.
    """
    # lazy: zrb internal (heavy via transitive) — the file tools load the
    # permission layer, which the engine itself loads.
    from zrb.llm.capabilities.sandbox.fs_policy import check_read, is_read_within
    from zrb.llm.capabilities.sandbox.state import get_effective_sandbox_policy
    from zrb.llm.capabilities.tool.file.read import read_file

    root = os.path.realpath(directory)

    # Unannotated like `read_file` itself, whose answer is a string or a
    # `ToolReturn` when the file is an image.
    async def read_for_judge(
        path: str, start_line: int = 1, end_line: int = -1, purpose: str = ""
    ):
        """Reads a script in the command's working directory.
        A configuration file, a credential and a path outside it are refused."""
        resolved = os.path.realpath(os.path.join(root, os.path.expanduser(path)))
        if not is_read_within(resolved, root):
            return (
                f"Error: '{path}' is outside {root}. [SYSTEM SUGGESTION]: Do not "
                "retry; judge the command from its own line."
            )
        # This call goes straight to `read_file`, so the gate the wrapped tools
        # pass through does not run: the deny-read roots and the configured
        # allow-list are asked here, or they are not asked at all.
        blocked = check_read(resolved, get_effective_sandbox_policy())
        if blocked:
            return (
                f"Error: {blocked}. [SYSTEM SUGGESTION]: Do not retry; judge the "
                "command from its own line."
            )
        if not is_script_name(resolved):
            return (
                f"Error: '{path}' is not a file a command runs. [SYSTEM "
                "SUGGESTION]: Do not retry; judge the command from its own line."
            )
        return await read_file(
            path=resolved,
            start_line=start_line,
            end_line=end_line,
            purpose=purpose,
        )

    read_for_judge.__name__ = "Read"
    return read_for_judge


def create_judge_read_boundary(directory: str) -> "AbstractContextManager[None]":
    """The run's sandbox, with reads confined to the directory the command runs in.

    The wrapper above refuses what the judge must not read; this is the floor
    under it, and the one that still holds if the tool list ever changes. The
    deny-read roots stay in force either way, so a key kept in the project is
    still a key. The sandbox is switched on for this one run even where the
    deployment leaves its chats uncontained — a boundary a setting can silently
    undo is not one.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.capabilities.sandbox.state import (
        get_effective_sandbox_policy,
        sandbox_policy,
    )

    return sandbox_policy(
        replace(get_effective_sandbox_policy(), enabled=True, read_paths=(directory,))
    )


def is_script_name(path: str) -> bool:
    """Whether a file's name is one a command runs, rather than one it reads.

    Judging a command needs the script it executes and the manifest that names
    its tasks. It does not need a configuration file, and a name outside this
    list is refused, which makes the judge answer `caution` — one more prompt,
    not one more secret in a model request.
    """
    name = os.path.basename(path).lower()
    return name in _SCRIPT_NAMES or name.endswith(_SCRIPT_SUFFIXES)
