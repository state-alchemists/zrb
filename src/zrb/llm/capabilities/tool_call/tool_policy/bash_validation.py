"""A policy that approves only the shell commands it can name as read-only.

A command holding a redirection, a pipe, a substitution or a second line goes on to the
next policy. No git command is on the list, because the repository itself can configure
programs that `git status` and `git diff` will run.
"""

import shlex
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from zrb.cmd.command import resolve_shell
from zrb.config.helper import get_shell_name
from zrb.llm.capabilities.tool_call.handler import ToolPolicy
from zrb.llm.capabilities.tool_call.shell_call import (
    is_sandbox_off,
    shell_command,
    shell_command_args,
)

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ToolCallPart
    from zrb.llm.contracts.ui.any_agent_output import AnyAgentOutput

# Plain-substring check, so even quoted occurrences require approval. "&"
# covers "&&"; "\n"/"\r" catch multi-command payloads; "<(" and "=(" (zsh) are
# process substitution, which runs its command just as "$(" does.
_DANGEROUS_SUBSTRINGS = (">", "|", ";", "&", "`", "$(", "<(", "=(", "\n", "\r")

# Shells whose `-c` evaluates POSIX shell syntax that `is_safe_command` vets.
_POSIX_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ash", "ksh", "mksh"})

# Read-only prefixes, matched case-insensitively and followed by end, space or tab.
#
# No git command is here. Even `git status`, `git diff`, `git log` and
# `git show` can run a program the repository itself configures —
# `core.fsmonitor` for status, `diff.external` and textconv drivers for the
# diff family — with no flag on the command line to inspect. They still run;
# the approval prompt or the judge decides them, and neither can be forged from
# a flag list that has to stay ahead of git's own option parser.
_SAFE_PREFIXES = (
    # File / directory listing
    "ls",
    "ll",
    "la",
    # Text output (safe without redirection, which the metachar check handles)
    "echo",
    "printf",
    "cat",
    "head",
    "tail",
    # Search
    "grep",
    "egrep",
    "fgrep",
    "rg",
    # System info
    "ps",
    "df",
    "du",
    "stat",
    "file",
    "uname",
    "hostname",
    "date",
    "whoami",
    "id",
    "groups",
    "uptime",
    # Path / environment
    "which",
    "type",
    "whereis",
    "pwd",
    # Not bare "env": `env FOO=1 rm -rf x` runs an arbitrary command.
    "printenv",
    # Count / sort (safe without redirect)
    "wc",
    "sort",
    "uniq",
    # Version queries
    "python --version",
    "python3 --version",
    "node --version",
    "npm --version",
    "pip --version",
    "pip3 --version",
    "pip show",
    "go version",
    "cargo --version",
    "rustc --version",
    "java -version",
    "java --version",
    "ruby --version",
    "docker --version",
    "kubectl version",
)

# Long options that run a program or write a file, per allowlisted command. An
# option matches by its exact name or by any prefix of it, because GNU sort and
# file accept unambiguous abbreviations (`sort --out=out.txt`).
_RG_UNSAFE_LONG_OPTIONS = ("pre", "pre-glob", "hostname-bin")
_SORT_UNSAFE_LONG_OPTIONS = ("output", "compress-program")
_FILE_UNSAFE_LONG_OPTIONS = ("compile",)
# `uniq` long options whose value may be the next word.
_UNIQ_VALUE_LONG_OPTIONS = ("skip-fields", "skip-chars", "check-chars")


def is_safe_command(command: str) -> bool:
    """Return True only when the command is known read-only with no dangerous metacharacters."""
    stripped = command.strip()
    for dangerous in _DANGEROUS_SUBSTRINGS:
        if dangerous in stripped:
            return False

    return is_safe_simple_command(stripped)


def is_safe_simple_command(command: str) -> bool:
    """Whether *command*, one simple command, starts with an allowlisted prefix.

    Takes no position on metacharacters: `is_safe_command` rejects them first,
    and a caller that has already split the line on its own operators (the
    read-only classifier the batch nudge uses) hands over one piece at a time.
    """
    stripped = command.strip()
    lower = stripped.lower()
    for prefix in _SAFE_PREFIXES:
        if (
            lower == prefix
            or lower.startswith(prefix + " ")
            or lower.startswith(prefix + "\t")
        ):
            return not _has_flag_that_runs_or_writes(stripped)

    return False


def bash_safe_command_policy() -> ToolPolicy:
    """ToolPolicy auto-approving Shell calls whose command is on the read-only allowlist."""

    async def _policy(
        ui: "AnyAgentOutput",
        call: "ToolCallPart",
        next_handler: Callable[["AnyAgentOutput", "ToolCallPart"], Awaitable[Any]],
    ) -> Any:
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.contracts.types import ToolApproved

        args = shell_command_args(call)
        if args is None:
            return await next_handler(ui, call)

        # A sandbox-escape request must always reach a human.
        if is_sandbox_off(args):
            return await next_handler(ui, call)

        # The allowlist vets POSIX shell syntax only; non-POSIX shells or
        # language runtimes (pwsh, cmd, node, python, etc.) must fall through.
        if not is_posix_shell(args):
            return await next_handler(ui, call)

        if is_safe_command(shell_command(args)):
            return ToolApproved()

        return await next_handler(ui, call)

    return _policy


def is_posix_shell(args: Mapping[str, object]) -> bool:
    """Whether *args*'s resolved shell uses the POSIX `-c` command flag."""
    raw_shell = args.get("shell", "")
    if raw_shell is None:
        raw_shell = ""
    if not isinstance(raw_shell, str):
        return False
    resolved_shell, shell_flag = resolve_shell(raw_shell)
    return shell_flag == "-c" and get_shell_name(resolved_shell) in _POSIX_SHELLS


def _is_unsafe_long_option(word: str, unsafe_names: tuple[str, ...]) -> bool:
    name = word[2:].split("=", 1)[0]
    return name != "" and any(unsafe.startswith(name) for unsafe in unsafe_names)


def _has_unsafe_option(
    args: list[str],
    unsafe_long: tuple[str, ...],
    unsafe_short: str,
    short_takes_value: str,
) -> bool:
    for word in args:
        if word == "--":
            return False
        if word.startswith("--"):
            if _is_unsafe_long_option(word, unsafe_long):
                return True
        elif word.startswith("-"):
            # Short options cluster (`-uo FILE`); the first one that takes a
            # value swallows the rest of the word.
            for letter in word[1:]:
                if letter in unsafe_short:
                    return True
                if letter in short_takes_value:
                    break
    return False


def _has_uniq_output_file(args: list[str]) -> bool:
    """`uniq [OPTION]... [INPUT [OUTPUT]]`: a second positional word is written to."""
    positionals = 0
    expecting_value = False
    options_done = False
    for word in args:
        if expecting_value:
            expecting_value = False
        elif options_done or word == "-" or not word.startswith("-"):
            positionals += 1
        elif word == "--":
            options_done = True
        elif word.startswith("--"):
            name, has_value, _ = word[2:].partition("=")
            expecting_value = not has_value and any(
                option.startswith(name) for option in _UNIQ_VALUE_LONG_OPTIONS
            )
        else:
            for index, letter in enumerate(word[1:], start=1):
                if letter in "fsw":
                    expecting_value = index == len(word) - 1
                    break
    return positionals > 1


def _has_expansion_hiding_option(args: list[str]) -> bool:
    """True when a word could expand into an option the checks never see.

    The shell expands `--pr${X}e` or `${X:---pre=cmd}` after the allowlist has
    looked at the text, so such words cannot be vetted and need a human.
    """
    for word in args:
        if word == "--":
            return False
        if word.startswith(("$", "{")):
            return True
        if word.startswith("-") and ("$" in word or "{" in word):
            return True
    return False


def _has_flag_that_runs_or_writes(command: str) -> bool:
    """True when an allowlisted command carries an option that runs a program or writes a file."""
    head = command.lower().split(None, 2)
    if not head or head[0] not in ("rg", "sort", "uniq", "file"):
        return False
    name = head[0]
    try:
        args = shlex.split(command)[1:]
    except ValueError:
        # Unbalanced quotes: the words cannot be read reliably.
        return True
    if _has_expansion_hiding_option(args):
        return True
    if name == "rg":
        return _has_unsafe_option(args, _RG_UNSAFE_LONG_OPTIONS, "", "")
    if name == "sort":
        return _has_unsafe_option(args, _SORT_UNSAFE_LONG_OPTIONS, "o", "kSTt")
    if name == "file":
        return _has_unsafe_option(args, _FILE_UNSAFE_LONG_OPTIONS, "C", "fFmeP")
    return _has_uniq_output_file(args)
