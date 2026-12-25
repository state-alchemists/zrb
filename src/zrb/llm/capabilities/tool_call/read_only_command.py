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

The answer is allowlist-based everywhere: a command that is not named here is not
read-only, and for a command that is, an option that is not named is not either.
The allowlist of plain commands (`ls`, `cat`, `rg`, `wc`, ...) is
`bash_validation`'s, reused rather than restated. What is added is what a
reminder can afford and an approval cannot: git's read subcommands
(`read_only_git`), `sed` as a filter (`read_only_sed`), `find` with listing
predicates only (`read_only_find`), `gh`'s read verbs and GET requests
(`read_only_gh`), and a leading `cd DIR &&` that only points the rest of the
chain somewhere. A standalone `cd` is not read-only: it changes the directory the
next calls depend on, so they are no round-trips to batch. Commands that run
what they are given (`xargs`, `env`, `awk`, `tee`, `sh`) are not on any list.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Mapping

from zrb.llm.capabilities.tool_call.read_only_find import is_read_only_find
from zrb.llm.capabilities.tool_call.read_only_gh import is_read_only_gh
from zrb.llm.capabilities.tool_call.read_only_git import is_read_only_git
from zrb.llm.capabilities.tool_call.read_only_options import option_spec, scan_options
from zrb.llm.capabilities.tool_call.read_only_sed import is_read_only_sed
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

# Allowlisted plain commands that still write or run something through one
# option or argument: `date -s`/`date MMDDhhmm` set the clock and `hostname NAME`
# renames the machine, so they get an option scan; a version query takes no
# argument at all (`python --version -c ...` is not a query).
_DATE_OPTIONS = option_spec(
    short_flags="uR",
    short_values="drv",
    long_flags="utc universal rfc-email",
    long_values="date reference",
)
_HOSTNAME_OPTIONS = option_spec(
    short_flags="sfiIdAay",
    long_flags="short fqdn ip-address all-ip-addresses domain alias yp nis long",
)
_VERSION_QUERIES = frozenset(
    {
        "python --version",
        "python3 --version",
        "node --version",
        "npm --version",
        "pip --version",
        "pip3 --version",
        "cargo --version",
        "rustc --version",
        "java -version",
        "java --version",
        "ruby --version",
        "docker --version",
    }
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
    parts = [(text.strip(), operator) for text, operator in segments if text.strip()]
    if not parts:
        return False
    (first, operator), rest = parts[0], parts[1:]
    if _is_cd(first):
        # `cd DIR && ...` only points the rest of the chain somewhere; alone, or
        # joined by anything but `&&`, it is a change of state.
        return operator == "&&" and bool(rest) and _is_every_part_read_only(rest)
    return _is_every_part_read_only(parts)


def _is_every_part_read_only(parts: list[tuple[str, str]]) -> bool:
    return all(_is_read_only_piece(piece) for piece, _ in parts)


def _split_words(piece: str) -> list[str] | None:
    try:
        return shlex.split(piece)
    except ValueError:
        return None


def _is_cd(piece: str) -> bool:
    """Whether *piece* is `cd DIR` with exactly one plain directory word."""
    words = _split_words(piece)
    return (
        words is not None
        and len(words) == 2
        and words[0] == "cd"
        and not words[1].startswith(("-", "$", "{"))
    )


def _split_segments(command: str) -> list[tuple[str, str]] | None:
    """The line cut at `&&`, `||`, `;` and `|`, or ``None`` if it holds anything else.

    Each segment comes with the operator that ends it, ``""`` for the last.

    Quotes are honoured, so a `|` or `>` inside an argument is an argument.
    Outside quotes a lone `&`, a `<`, a parenthesis or a redirect that writes is
    not something to split on but a reason to give up.
    """
    top_level = _top_level_flags(command)
    if top_level is None:
        return None
    segments: list[tuple[str, str]] = []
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
            segments.append(("".join(current), operator))
            current = []
            index += len(operator)
            continue
        if char in "&<>()":
            return None
        current.append(char)
        index += 1
    segments.append(("".join(current), ""))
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
    words = _split_words(piece)
    if not words:
        return False
    name, rest = words[0], words[1:]
    check = _FAMILY_CHECKS.get(name)
    if check is not None:
        return check(rest)
    return _is_read_only_plain(words) and is_safe_simple_command(piece)


def _is_read_only_plain(words: list[str]) -> bool:
    """The extra option checks for the plain commands that need one."""
    name = words[0]
    if " ".join(words[:2]) in _VERSION_QUERIES:
        return len(words) == 2
    if name == "date":
        return _is_read_only_date(words[1:])
    if name == "hostname":
        return _is_read_only_hostname(words[1:])
    return True


def _is_read_only_date(rest: list[str]) -> bool:
    """`date` as a clock reader: a `+FORMAT`, never the time to set."""
    scanned = scan_options(rest, _DATE_OPTIONS)
    return scanned is not None and all(
        word.startswith("+") for word in scanned.positionals
    )


def _is_read_only_hostname(rest: list[str]) -> bool:
    """`hostname` as a reader: no name to set, no file to read it from."""
    scanned = scan_options(rest, _HOSTNAME_OPTIONS)
    return scanned is not None and not scanned.positionals


_FAMILY_CHECKS: dict[str, Callable[[list[str]], bool]] = {
    "git": is_read_only_git,
    "sed": is_read_only_sed,
    "find": is_read_only_find,
    "gh": is_read_only_gh,
    "jq": lambda rest: True,
}
"""Commands with a module or a rule of their own, by name."""
