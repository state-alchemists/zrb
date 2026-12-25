"""Whether a `Shell` call only looks: the question the batch nudge asks of it.

`bash_safe_command_policy` answers a stricter one — may this run with nobody
asked — and so refuses every git command, every pipe and every `&&`. The batch
nudge needs the common shape of an investigation instead: `cd repo && git log
--oneline -5`, `git diff | head`, `rg foo src | wc -l`. A wrong answer here costs
one harmless reminder, not a destructive run, so the bar is "reads and does not
write", decided piece by piece: the line is split on its own operators (`&&`,
`||`, `;`, `|`), every piece must be read-only, and anything the splitter cannot
vouch for — a redirect to a file, a substitution, a background `&`, a subshell,
a second line — makes the whole line not read-only.

The allowlist of plain commands (`ls`, `cat`, `rg`, `wc`, ...) is
`bash_validation`'s, reused rather than restated. What is added is what a
reminder can afford and an approval cannot: git's read subcommands, `cd`,
`sed` without `-i`, `find` without an action, and `gh`'s read verbs.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping

from zrb.llm.capabilities.tool_call.shell_call import (
    COMMAND_ARG,
    is_sandbox_off,
    shell_command,
)
from zrb.llm.capabilities.tool_call.tool_policy.bash_validation import (
    is_posix_shell,
    is_safe_simple_command,
)

# Constructs that run something the splitter cannot see into, wherever they sit.
_OPAQUE_SUBSTRINGS = ("`", "$(", "<(", "=(", "\n", "\r")

# Redirects that write nothing: fd duplication (`2>&1`) and the null device.
_HARMLESS_REDIRECT = re.compile(r"(?:\d?>&\d|(?:\d|&)?>>?\s*/dev/null)(?=\s|$|[;&|])")

_OPERATORS = ("&&", "||", ";", "|")

_GIT_READ_SUBCOMMANDS = frozenset(
    {
        "status",
        "log",
        "diff",
        "show",
        "blame",
        "rev-parse",
        "rev-list",
        "ls-files",
        "ls-tree",
        "grep",
        "describe",
        "shortlog",
        "cat-file",
        "diff-tree",
        "merge-base",
        "show-ref",
        "name-rev",
    }
)
# Options before the subcommand that change nothing about what it does.
_GIT_HARMLESS_GLOBAL_OPTIONS = frozenset({"--no-pager", "-P", "--no-optional-locks"})
# Options that make a read subcommand write a file or hand the output to a program.
_GIT_WRITING_OPTIONS = ("--output", "-O", "--open-files-in-pager")
_GIT_LISTING_OPTIONS = frozenset(
    {"-l", "--list", "--merged", "--no-merged", "--contains", "--points-at"}
)
_GIT_BRANCH_TAG_WRITING_OPTIONS = frozenset(
    {
        "-d",
        "-D",
        "-m",
        "-M",
        "-c",
        "-C",
        "-f",
        "-s",
        "-u",
        "-F",
        "-t",
        "--delete",
        "--move",
        "--copy",
        "--force",
        "--track",
        "--set-upstream-to",
        "--unset-upstream",
        "--edit-description",
        "--sign",
    }
)

_FIND_ACTIONS = frozenset(
    {
        "-delete",
        "-exec",
        "-execdir",
        "-ok",
        "-okdir",
        "-fprint",
        "-fprint0",
        "-fprintf",
        "-fls",
    }
)

# `sed`'s `w`/`W`/`e` commands and the `w` flag of `s///` write or execute.
_SED_WRITING_SCRIPT = re.compile(r"(?:^|[;{}\s'\"])[weW]\s+\S|/[gpiI0-9]*w\s*\S")

_GH_READ_VERBS = {
    "pr": frozenset({"view", "list", "diff", "checks", "status"}),
    "issue": frozenset({"view", "list", "status"}),
    "run": frozenset({"view", "list"}),
    "release": frozenset({"view", "list"}),
    "repo": frozenset({"view"}),
    "auth": frozenset({"status"}),
}
_GH_API_WRITING_OPTIONS = frozenset(
    {"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"}
)


def is_read_only_shell(args: Mapping[str, object]) -> bool:
    """Whether the `Shell` call carrying *args* only reads.

    A call outside the sandbox, a background one and one in a non-POSIX shell
    are never read-only: the first is a human's decision, the second is not a
    round-trip to batch, and the third is syntax the splitter does not know.
    """
    if is_sandbox_off(args) or args.get("background"):
        return False
    command = args.get(COMMAND_ARG)
    if not isinstance(command, str) or not command.strip():
        return False
    if not is_posix_shell(args):
        return False
    return is_read_only_command(shell_command(dict(args)))


def is_read_only_command(command: str) -> bool:
    """Whether every piece of the POSIX command line *command* only reads."""
    if any(opaque in command for opaque in _OPAQUE_SUBSTRINGS):
        return False
    segments = _split_segments(command)
    if segments is None:
        return False
    pieces = [segment.strip() for segment in segments if segment.strip()]
    return bool(pieces) and all(_is_read_only_piece(piece) for piece in pieces)


def _split_segments(command: str) -> list[str] | None:
    """The line cut at `&&`, `||`, `;` and `|`, or ``None`` if it holds anything else.

    Quotes are honoured, so a `|` or `>` inside an argument is an argument.
    Outside quotes a lone `&`, a `<`, a parenthesis or a redirect that writes is
    not something to split on but a reason to give up.
    """
    top_level = _top_level_flags(command)
    if top_level is None:
        return None
    segments: list[str] = []
    current: list[str] = []
    index = 0
    while index < len(command):
        char = command[index]
        if not top_level[index]:
            current.append(char)
            index += 1
            continue
        redirect_end = _harmless_redirect_end(command, index)
        if redirect_end:
            index = redirect_end
            continue
        operator = next((op for op in _OPERATORS if command.startswith(op, index)), "")
        if operator:
            segments.append("".join(current))
            current = []
            index += len(operator)
            continue
        if char in "&<>()":
            return None
        current.append(char)
        index += 1
    segments.append("".join(current))
    return segments


def _top_level_flags(command: str) -> list[bool] | None:
    """For each character, whether it sits outside quotes and is not escaped.

    ``None`` for an unterminated quote, which is a line nobody can vouch for.
    """
    flags: list[bool] = []
    quote = ""
    escaped = False
    for char in command:
        if escaped:
            escaped = False
            flags.append(False)
        elif quote:
            escaped = char == "\\" and quote == '"'
            quote = "" if char == quote else quote
            flags.append(False)
        elif char == "\\":
            escaped = True
            flags.append(False)
        elif char in "'\"":
            quote = char
            flags.append(False)
        else:
            flags.append(True)
    return None if quote else flags


def _harmless_redirect_end(command: str, index: int) -> int:
    """Where a redirect that writes nothing, starting a word at *index*, ends; else 0."""
    if index and not command[index - 1].isspace():
        return 0
    match = _HARMLESS_REDIRECT.match(command, index)
    return match.end() if match else 0


def _is_read_only_piece(piece: str) -> bool:
    """Whether one simple command, free of operators, only reads."""
    try:
        words = shlex.split(piece)
    except ValueError:
        return False
    if not words:
        return True
    name, rest = words[0], words[1:]
    if name == "cd":
        return True
    if name == "git":
        return _is_read_only_git(rest)
    if name == "sed":
        return _is_read_only_sed(rest, piece)
    if name == "find":
        return not any(word in _FIND_ACTIONS for word in rest)
    if name == "gh":
        return _is_read_only_gh(rest)
    if name == "jq":
        return True
    return is_safe_simple_command(piece)


def _is_read_only_git(words: list[str]) -> bool:
    """A git read subcommand, with no `-c` and nothing that writes a file."""
    parsed = _split_git_words(words)
    if parsed is None:
        return False
    subcommand, rest = parsed
    if subcommand in _GIT_READ_SUBCOMMANDS:
        return not any(word.startswith(_GIT_WRITING_OPTIONS) for word in rest)
    check = _GIT_LISTING_CHECKS.get(subcommand)
    return check is not None and check(rest)


def _split_git_words(words: list[str]) -> tuple[str, list[str]] | None:
    """The subcommand and its words, past the global options that change nothing."""
    index = 0
    while index < len(words) and words[index].startswith("-"):
        option = words[index]
        if option == "-C" and index + 1 < len(words):
            index += 2
        elif option in _GIT_HARMLESS_GLOBAL_OPTIONS or option.startswith(
            ("--git-dir=", "--work-tree=")
        ):
            index += 1
        else:
            return None
    if index >= len(words):
        return None
    return words[index], words[index + 1 :]


def _is_read_only_branch(rest: list[str]) -> bool:
    """`git branch` as a listing, never as a creation, a rename or a deletion."""
    if any(word in _GIT_BRANCH_TAG_WRITING_OPTIONS for word in rest):
        return False
    if any(word in _GIT_LISTING_OPTIONS for word in rest):
        return True
    return all(word.startswith("-") for word in rest)


def _is_read_only_tag(rest: list[str]) -> bool:
    """`git tag` as a listing; `-a` annotates a new tag where `branch -a` lists."""
    return "-a" not in rest and _is_read_only_branch(rest)


def _is_read_only_remote(rest: list[str]) -> bool:
    return rest in ([], ["-v"], ["--verbose"]) or rest[:1] in (["show"], ["get-url"])


def _is_read_only_config(rest: list[str]) -> bool:
    return rest[:1] in (["--get"], ["--get-all"], ["--list"], ["-l"])


_GIT_LISTING_CHECKS = {
    "branch": _is_read_only_branch,
    "tag": _is_read_only_tag,
    "remote": _is_read_only_remote,
    "stash": lambda rest: rest[:1] in (["list"], ["show"]),
    "worktree": lambda rest: rest[:1] == ["list"],
    "config": _is_read_only_config,
}
"""Subcommands that read or write by their arguments, each with its own check."""


def _is_read_only_sed(words: list[str], piece: str) -> bool:
    """`sed` as a filter: no in-place edit, no `w`/`e` command."""
    for word in words:
        if word.startswith("--"):
            if "--in-place".startswith(word.split("=", 1)[0]) and len(word) > 2:
                return False
        elif word.startswith("-") and "i" in word[1:]:
            return False
    return _SED_WRITING_SCRIPT.search(piece) is None


def _is_read_only_gh(words: list[str]) -> bool:
    """A `gh` read verb, or `gh api` with nothing that makes it a write."""
    if not words:
        return False
    if words[0] == "api":
        return not any(
            word.split("=", 1)[0] in _GH_API_WRITING_OPTIONS for word in words[1:]
        )
    verbs = _GH_READ_VERBS.get(words[0])
    return verbs is not None and len(words) > 1 and words[1] in verbs
