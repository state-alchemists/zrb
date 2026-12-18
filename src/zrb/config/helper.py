"""The small helpers the config layer needs: env lookup, shell discovery, log level, token thresholds.

A shell setting is resolved to one that exists on this machine — Git Bash on
Windows, since zrb's own commands are POSIX — and compared by its bare name
rather than by its path. The compaction-trigger ceiling is documented beside
its constant.
"""

import logging
import ntpath
import os
import platform
import re
import shutil
from functools import lru_cache

# Re-exported so `is_termux` stays importable from here.
from zrb.util.platform import is_termux  # noqa: F401


def get_env(
    env_name: str | list[str], default: str = "", prefix: str | None = None
) -> str:
    """Read the first set variable among *env_name*, under *prefix*.

    The prefix is resolved at call time from the white-label meta-variable
    when the caller does not pass one, so a rebranded distribution is not
    tied to the default ``ZRB`` namespace.
    """
    if prefix is None:
        prefix = os.getenv("_ZRB_ENV_PREFIX", "ZRB")
    env_name_list = env_name if isinstance(env_name, list) else [env_name]
    for name in env_name_list:
        value = os.getenv(f"{prefix}_{name}", None)
        if value is not None:
            return value
    return default


@lru_cache(maxsize=1)
def get_windows_posix_shell() -> str:
    """Absolute path to a real POSIX shell on Windows, or `""` when there is none.

    `shutil.which("bash")` finds `System32\\bash.exe`, the WSL launcher,
    which is not a usable shell here. Git for Windows' bash is located from
    `git` on PATH, then the standard install roots, then PATH (rejecting hits
    under the Windows directory). Returns "" on non-Windows platforms.

    Cached: `CFG.SHELL` reads hit this on every command. Tests stubbing
    `shutil.which`/`os.path.isfile` need `cache_clear()` (`conftest` does it).
    """
    if platform.system() != "Windows":
        return ""
    # `ntpath` keeps the lookup testable from any platform.
    candidates = []
    git_path = shutil.which("git")
    if git_path:
        # <root>/cmd/git.exe or <root>/bin/git.exe -> <root>/bin/bash.exe
        git_root = ntpath.dirname(ntpath.dirname(git_path))
        candidates.append(ntpath.join(git_root, "bin", "bash.exe"))
    local_programs = os.getenv("LOCALAPPDATA", "")
    for base in (
        os.getenv("ProgramFiles", ""),
        os.getenv("ProgramW6432", ""),
        os.getenv("ProgramFiles(x86)", ""),
        ntpath.join(local_programs, "Programs") if local_programs else "",
    ):
        if base:
            candidates.append(ntpath.join(base, "Git", "bin", "bash.exe"))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    for name in ("bash", "sh"):
        found = shutil.which(name)
        if found and not _is_in_windows_dir(found):
            return found
    return ""


_EXE_SUFFIX = re.compile(r"\.exe$", re.IGNORECASE)


def get_shell_name(shell: str) -> str:
    """The bare shell name behind a shell setting: `bash` for `bash`,
    `/bin/bash` and `C:\\Program Files\\Git\\bin\\bash.exe` alike.

    Compare shell settings through this: on Windows they are absolute `.exe`
    paths. Both separators are split on, whatever the running platform.
    """
    return _EXE_SUFFIX.sub("", re.split(r"[\\/]", shell)[-1]).lower()


def get_current_shell() -> str:
    """Return the name of a shell that actually exists on this system.

    Names are verified with ``shutil.which``; the final fallbacks (``sh`` /
    ``cmd``) are effectively always present.
    """
    if platform.system() == "Windows":
        # zrb's own shell commands are POSIX, so prefer Git Bash.
        posix_shell = get_windows_posix_shell()
        if posix_shell:
            return posix_shell
        for candidate in ("pwsh", "powershell"):
            if shutil.which(candidate):
                return candidate
        return "cmd"
    current_shell = os.getenv("SHELL", "")
    if get_shell_name(current_shell) == "zsh" and shutil.which("zsh"):
        return "zsh"
    for candidate in ("bash", "sh"):
        if shutil.which(candidate):
            return candidate
    return "sh"


def get_default_diff_edit_command(editor: str) -> str:
    if editor in [
        "code",
        "vscode",
        "vscodium",
        "windsurf",
        "cursor",
        "zed",
        "zeditor",
        "agy",
    ]:
        return f"{editor} --wait --diff {{old}} {{new}}"
    if editor == "emacs":
        return 'emacs --eval \'(ediff-files "{old}" "{new}")\''
    if editor in ["nvim", "vim"]:
        return (
            f"{editor} -d {{old}} {{new}} "
            "-i NONE "
            '-c "wincmd h | set readonly | wincmd l" '
            '-c "highlight DiffAdd cterm=bold ctermbg=22 guibg=#005f00 | highlight DiffChange cterm=bold ctermbg=24 guibg=#005f87 | highlight DiffText ctermbg=21 guibg=#0000af | highlight DiffDelete ctermbg=52 guibg=#5f0000" '  # noqa
            '-c "set showtabline=2 | set tabline=[Instructions]\\ :wqa(save\\ &\\ quit)\\ \\|\\ i/esc(toggle\\ edit\\ mode)" '  # noqa
            '-c "wincmd h | setlocal statusline=OLD\\ FILE" '
            '-c "wincmd l | setlocal statusline=%#StatusBold#NEW\\ FILE\\ :wqa(save\\ &\\ quit)\\ \\|\\ i/esc(toggle\\ edit\\ mode)" '  # noqa
            '-c "autocmd BufWritePost * wqa"'
        )
    return 'vimdiff {old} {new} +"setlocal ro" +"wincmd l" +"autocmd BufWritePost <buffer> qa"'  # noqa


def get_log_level(level: str) -> int:
    level = level.upper()
    log_levels = {
        "CRITICAL": logging.CRITICAL,
        "FATAL": logging.CRITICAL,
        "ERROR": logging.ERROR,
        "WARN": logging.WARNING,
        "WARNING": logging.WARNING,
        "INFO": logging.INFO,
        "DEBUG": logging.DEBUG,
        "NOTSET": logging.NOTSET,
    }
    if level in log_levels:
        return log_levels[level]
    return logging.WARNING


def scale_token_threshold(factor: float, tokens: int) -> int:
    return round(factor * tokens)


def get_max_token_threshold(
    factor: float, max_tokens_per_minute: int, max_tokens_per_request: int
) -> int:
    return scale_token_threshold(
        factor, min(max_tokens_per_minute, max_tokens_per_request)
    )


CONVERSATIONAL_TRIGGER_DEFAULT_CEILING = 200_000
"""Ceiling on the *default* compaction trigger, in tokens.

The trigger defaults to the smaller of this and 75% of the model's budget. A
window large enough to hold half a million tokens would otherwise let one
conversation grow until it reaches the trigger, and every round re-sends the
whole conversation, so the size the history is allowed to reach matters more
than how often it is compressed: past this point the extra context is paid for
on every round that follows.

It is a ceiling on the *default* only. An explicitly configured
`LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD` keeps the value it was
given, clamped to that 75% budget and no further.

Both places that compute the default apply it: the config default a reader
sees, and `create_summarizer_history_processor`'s per-request recomputation
against the run's actual model, which is the one the chat path uses.
"""


def limit_token_threshold(
    threshold: int,
    factor: float,
    max_tokens_per_minute: int,
    max_tokens_per_request: int,
) -> int:
    return min(
        threshold,
        get_max_token_threshold(factor, max_tokens_per_minute, max_tokens_per_request),
    )


def _is_in_windows_dir(path: str) -> bool:
    """Whether *path* sits under the Windows directory, where the only `bash`
    is the WSL launcher."""
    system_root = os.getenv("SystemRoot") or "C:\\Windows"
    prefix = ntpath.normcase(system_root).rstrip("\\") + "\\"
    return ntpath.normcase(path).startswith(prefix)
