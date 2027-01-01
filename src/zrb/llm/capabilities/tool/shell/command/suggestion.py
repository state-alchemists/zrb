"""The next action worth taking after a command's result, as the model reads it."""

import platform

from zrb.llm.capabilities.sandbox.os_sandbox import shell_containment_state
from zrb.llm.capabilities.sandbox.state import get_effective_sandbox_policy

_PERMISSION_DENIED_DEFAULT = (
    "[SYSTEM SUGGESTION]: Permission denied. Look for a user-level "
    "fix first: install to the user's prefix, use a non-privileged "
    "port or path, or check the file's owner and group. Reaching for "
    "sudo is a last resort, and only if it is actually available."
)
_PERMISSION_DENIED_SEATBELT = (
    "[SYSTEM SUGGESTION]: Permission denied. Look for a user-level "
    "fix first: install to the user's prefix, use a non-privileged "
    "port or path, or check the file's owner and group. Under the macOS "
    "sandbox, setuid binaries such as sudo cannot run; if a write was "
    "refused, stay within the sandbox writable roots or ask the user to "
    "extend them."
)

_OUTPUT_SUGGESTIONS: tuple[tuple[tuple[str, ...], str], ...] = (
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
)


def _is_macos_seatbelt_active() -> bool:
    """Whether commands are currently running inside macOS Seatbelt.

    Setuid binaries (`/bin/ps`, `sudo`) fail with `Operation not permitted`
    under Seatbelt, so suggestions avoid recommending them there.
    """
    return (
        platform.system() == "Darwin"
        and shell_containment_state(get_effective_sandbox_policy()) == "contained"
    )


def _process_check_command(target: str, seatbelt_active: bool) -> str:
    if seatbelt_active:
        return f"pgrep -fl {target}"
    return f"ps aux | grep {target}"


def suggest_next_step(
    command: str,
    stdout_str: str,
    stderr_str: str,
    timed_out: bool,
    timeout: int,
    flooded: bool,
    total_chars: int,
) -> str:
    """Map a recognizable failure shape to the next action worth taking."""
    seatbelt_active = _is_macos_seatbelt_active()
    if timed_out:
        return _create_timeout_suggestion(
            timeout, flooded, total_chars, seatbelt_active=seatbelt_active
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
    if "permission denied" in combined_output:
        return (
            _PERMISSION_DENIED_SEATBELT
            if seatbelt_active
            else _PERMISSION_DENIED_DEFAULT
        )
    if any(m in combined_output for m in ("econnrefused", "connection refused")):
        check_cmd = _process_check_command("<service>", seatbelt_active)
        return (
            "[SYSTEM SUGGESTION]: Connection refused. "
            "The target service may not be running. "
            f"Check with '{check_cmd}' or 'docker ps' before retrying."
        )
    for markers, message in _OUTPUT_SUGGESTIONS:
        if any(marker in combined_output for marker in markers):
            return message
    return ""


def _create_timeout_suggestion(
    timeout: int,
    flooded: bool,
    total_chars: int,
    *,
    seatbelt_active: bool = False,
) -> str:
    """Tell a hung process apart from one drowning in its own output."""
    if flooded:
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
    check_cmd = _process_check_command("<name>", seatbelt_active)
    return (
        "[SYSTEM SUGGESTION]: The command timed out and the tool terminated "
        f"it — there is nothing left to kill. {keep_running} If it was meant "
        f"to finish, do not re-run it unchanged: '{check_cmd}' tells "
        "you whether anything survived the kill. If nothing did, it was "
        "genuinely too slow or blocked — scope the work to a path, add a "
        "summarizing flag, or pass a non-interactive flag like '-y' or "
        "'CI=true' before retrying. Next time, prefer the bounded form up front."
    )
