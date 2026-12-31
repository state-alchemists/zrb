"""LLM tool sandbox configuration.

It gates in-process file tools and wraps shell commands when enabled.
"""

from __future__ import annotations

from zrb.config.env_field import EnvField, expanduser_path_list, on_off, path_list_join
from zrb.util.string.conversion import to_boolean


def to_sandbox_fallback(raw: str) -> str:
    """Normalize the fallback choice, rejecting anything that is not a choice.

    A security control must not lose its meaning to case or whitespace: an
    unrecognized value would otherwise reach the resolver and take whichever
    branch the comparison happened to miss.
    """
    fallback = raw.strip().lower()
    if fallback not in ("warn", "deny"):
        raise ValueError(f"unknown sandbox fallback {raw!r}; use one of: warn, deny")
    return fallback


# Shared by the config default and sandbox resolver; missing paths are skipped.
DEFAULT_LLM_SANDBOX_DENY_READ_PATHS: tuple[str, ...] = (
    "~/.ssh",
    "~/.aws",
    "~/.azure",
    "~/.config/gcloud",
    "~/.kube",
    "~/.gnupg",
    "~/.netrc",
    "~/.npmrc",
    "~/.pypirc",
    "~/.git-credentials",
    "~/.docker/config.json",
    "~/.config/gh",
    "~/Library/Keychains",
    "~/AppData/Roaming/gcloud",
)


class LLMSandboxMixin:
    ENV_PREFIX: str

    def __init__(self):
        self.DEFAULT_LLM_SANDBOX_ENABLED: str = "true"
        self.DEFAULT_LLM_SANDBOX_OS_SHELL: str = "off"
        self.DEFAULT_LLM_SANDBOX_WRITABLE_PATHS: str = ""
        self.DEFAULT_LLM_SANDBOX_DENY_READ_PATHS: str = path_list_join(
            DEFAULT_LLM_SANDBOX_DENY_READ_PATHS
        )
        self.DEFAULT_LLM_SANDBOX_FALLBACK: str = "warn"
        self.DEFAULT_LLM_SANDBOX_ALLOW_ESCAPE_ENABLED: str = "true"
        super().__init__()

    LLM_SANDBOX_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Master switch for the LLM tool sandbox. On by default, so the "
            "filesystem gate contains the file tools (Write, Edit, RM, MV and "
            "unvetted tools) without any setup; the spawned-command wrapper is "
            "a separate choice, and LLM_SANDBOX_OS_SHELL decides whether "
            "commands are wrapped too."
        ),
    )

    LLM_SANDBOX_OS_SHELL = EnvField(
        doc=(
            "OS-level shell sandboxing mode:\n"
            "- 'off' (default): keeps only the Python-level filesystem gate, so "
            "spawned commands run exactly as they always have. bwrap's private "
            "PID namespace would otherwise refuse Shell(background=True) and "
            "kill a command that outruns its timeout instead of backgrounding "
            "it.\n"
            "- 'auto': also wraps shell commands with sandbox-exec (macOS) or "
            "bwrap (Linux) when available."
        ),
    )

    LLM_SANDBOX_WRITABLE_PATHS = EnvField(
        expanduser_path_list,
        serialize=path_list_join,
        doc=(
            "Colon-separated (semicolon on Windows) directories LLM tool "
            "calls may write to. Empty "
            "(default) means automatic: the current working directory, the "
            "system temp directory, and LLM_WORKTREE_DIR. An explicit list is "
            "exact; add the worktree directory there to use worktrees."
        ),
    )

    LLM_SANDBOX_DENY_READ_PATHS = EnvField(
        expanduser_path_list,
        serialize=path_list_join,
        doc=(
            "Colon-separated (semicolon on Windows) paths LLM tool calls "
            "may never read (credential "
            "stores). Setting this replaces the built-in default list."
        ),
    )

    LLM_SANDBOX_FALLBACK = EnvField(
        to_sandbox_fallback,
        doc=(
            "Behavior when no OS-level sandbox mechanism exists (Windows, or "
            "Linux without bwrap):\n"
            "- 'warn': runs the shell command unsandboxed with a visible warning.\n"
            "- 'deny': refuses to run it."
        ),
    )

    LLM_SANDBOX_ALLOW_ESCAPE_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Whether the dangerously_skip_sandbox tool argument is honored. "
            "When false, escape requests are blocked outright. Set false for "
            "non-interactive deployments (CI) where no human reviews approvals."
        ),
    )
