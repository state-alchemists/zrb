"""The next action worth taking after a command's result, as the model reads it."""

from zrb.config.config import CFG

_OUTPUT_SUGGESTIONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("permission denied",),
        "[SYSTEM SUGGESTION]: Permission denied. Look for a user-level "
        "fix first: install to the user's prefix, use a non-privileged "
        "port or path, or check the file's owner and group. Reaching for "
        "sudo is a last resort, and only if it is actually available.",
    ),
    (
        ("address already in use", "eaddrinuse"),
        "[SYSTEM SUGGESTION]: A port is already in use. "
        "Find the holder with 'lsof -i :<port>' or 'ss -tlnp | grep <port>' "
        "before killing or choosing a different port.",
    ),
    (
        ("command not found",),
        "[SYSTEM SUGGESTION]: Command not found. "
        "Check that the tool is installed and on PATH. "
        "If using a virtualenv or nvm/pyenv, verify it is activated.",
    ),
    (
        ("no module named", "modulenotfounderror"),
        "[SYSTEM SUGGESTION]: Python module not found. "
        "Verify the virtualenv is activated and run 'pip install <package>' if missing.",
    ),
    (
        ("econnrefused", "connection refused"),
        "[SYSTEM SUGGESTION]: Connection refused. "
        "The target service may not be running. "
        "Check with 'ps aux | grep <service>' or 'docker ps' before retrying.",
    ),
)


def suggest_next_step(
    command: str,
    stdout_str: str,
    stderr_str: str,
    timed_out: bool,
    timeout: int,
    flooded: bool,
    total_chars: int,
    background_available: bool = True,
) -> str:
    """Map a recognizable failure shape to the next action worth taking."""
    if timed_out:
        return _create_timeout_suggestion(
            timeout, flooded, total_chars, background_available=background_available
        )
    combined_output = (stdout_str + stderr_str).lower()
    if "lock" in combined_output and any(
        tool in command for tool in ("apt", "brew", "dpkg")
    ):
        return (
            "[SYSTEM SUGGESTION]: A package manager lock was detected. "
            "Another installation process might be running. "
            "Do NOT force kill it immediately. Wait a moment and check running processes."
        )
    for markers, message in _OUTPUT_SUGGESTIONS:
        if any(marker in combined_output for marker in markers):
            return message
    return ""


def _create_timeout_suggestion(
    timeout: int,
    flooded: bool,
    total_chars: int,
    background_available: bool = True,
) -> str:
    """Tell a hung process apart from one drowning in its own output."""
    if not background_available:
        keep_running = (
            "If it is meant to keep running, background shells are "
            "unavailable while the Linux sandbox uses a private PID "
            "namespace; run it in the foreground or set "
            f"{CFG.ENV_PREFIX}_LLM_SANDBOX_OS_SHELL=off to enable one."
        )
    elif flooded:
        keep_running = "If it is meant to keep running, use background=True instead."
    else:
        keep_running = (
            "If it was meant to keep running (a server, watcher, or tail -f), "
            "re-run it with background=True and check it with MonitorProcess."
        )
    if flooded:
        return (
            "[SYSTEM SUGGESTION]: The command timed out after "
            f"{timeout}s having already produced {total_chars} characters — it "
            "was still writing, not waiting on input. Do not re-run it "
            "unchanged. Re-run a bounded form: scope it to a path, add a "
            "summarizing flag (`git diff --stat`, `--name-only`, `-l`), pipe "
            "through `head`/`wc -l`, or redirect to a file and Grep that. "
            f"{keep_running}"
        )
    return (
        "[SYSTEM SUGGESTION]: The command timed out and the tool terminated "
        f"it — there is nothing left to kill. {keep_running} If it was meant "
        "to finish, do not re-run it unchanged: 'ps aux | grep <name>' tells "
        "you whether anything survived the kill. If nothing did, it was "
        "genuinely too slow or blocked — scope the work to a path, add a "
        "summarizing flag, or pass a non-interactive flag like '-y' or "
        "'CI=true' before retrying. Next time, prefer the bounded form up front."
    )
