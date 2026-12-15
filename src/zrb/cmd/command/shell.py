"""Resolving the shell that runs a command, and wrapping its argv."""

import os
import shutil

from zrb.config.config import CFG
from zrb.config.helper import get_shell_name, get_windows_posix_shell


def resolve_shell(shell: str = "") -> tuple[str, str]:
    """Resolve a shell name (empty means ``CFG.SHELL``) into ``(shell, flag)``.

    On Windows a bare ``bash``/``sh`` resolves to a real POSIX shell, since a
    PATH lookup finds ``System32\\bash.exe``, the WSL launcher. See
    ``get_windows_posix_shell``.
    """
    shell = shell or CFG.SHELL
    flag = get_shell_flag(shell)
    # Only a bare name needs resolving to a path.
    if shell.lower() in ("bash", "sh"):
        shell = get_windows_posix_shell() or shell
    return shell, flag


def get_shell_flag(shell: str) -> str:
    """The "run this string" flag for *shell*, looked up by shell name so an
    absolute path such as `C:\\...\\pwsh.exe` still gets `-Command`; `-c`
    for anything unlisted."""
    return _SHELL_FLAGS.get(get_shell_name(shell), "-c")


def with_shell_prelude(shell: str, command: str) -> str:
    """Put *command* behind the options that make *shell* run it as written.

    zsh reads an unquoted `=` word as a command lookup (`echo ===` fails with
    "=== not found") and aborts a command whose glob matches nothing ("no
    matches found"). A command written for bash meets both, and neither is the
    failure it was after, so zsh gets the bash behaviour for these two. Any
    other shell, and an empty command, is returned unchanged.
    """
    if get_shell_name(shell) != "zsh" or not command.strip():
        return command
    return f"{_ZSH_PRELUDE}\n{command}"


def create_yielding_argv(argv: list[str]) -> list[str]:
    """Wrap *argv* so it yields to zrb: the OOM killer takes it (and what it
    spawns) before zrb, and the scheduler runs zrb's TUI and speech first.

    An agent's test suite or build is the usual reason the machine runs out of
    memory, and the chat is the process worth keeping. Unchanged on Windows,
    or when ``sh``, ``nice`` or the command itself is not found, so a missing
    program still fails with its own "not found".
    """
    if os.name == "nt" or not all(shutil.which(p) for p in ("sh", "nice", argv[0])):
        return argv
    return ["sh", "-c", _YIELD_TO_PARENT, "sh", *argv]


_ZSH_PRELUDE = "setopt NO_NOMATCH NO_EQUALS"

_SHELL_FLAGS = {
    "node": "-e",
    "ruby": "-e",
    "php": "-r",
    "pwsh": "-Command",
    "powershell": "-Command",
    "cmd": "/c",
}

# The redirect fails quietly where /proc does not exist (macOS); `exec` keeps
# the pid, so the process group the caller kills is still this one.
_YIELD_TO_PARENT = (
    '{ echo 1000 > /proc/self/oom_score_adj; } 2>/dev/null; exec nice -n 10 "$@"'
)
