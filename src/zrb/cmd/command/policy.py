"""The shell commands and patterns zrb reports as unrecommended."""

import re


def check_unrecommended_commands(cmd_script: str) -> dict[str, str]:
    """Violating commands/patterns found in *cmd_script*, mapped to why each
    is unrecommended (non-POSIX, platform-inconsistent, or unsafe)."""
    banned_commands = {
        "column": "Command isn't included in Ubuntu packages and is not POSIX compliant",
        "eval": "Avoid eval as it can accidentally execute arbitrary strings",
        "realpath": "Not available by default on OSX",
        "source": "Not POSIX compliant; use '.' instead",
        "which": "Command in not POSIX compliant, use command -v",
    }
    banned_substrings = {
        "<(": "Process substitution isn't POSIX compliant and causes trouble",
    }
    banned_commands_regex = {
        r"grep.* -y": "grep -y does not work on Alpine; use grep -i",
        r"grep.* -P": "grep -P is not valid on OSX",
        r'readlink.+-.*f.+["$]': "readlink -f behaves differently on OSX",
        r"sort.*-V": "sort -V is not supported everywhere",
        r"sort.*--sort-versions": "sort --sort-version is not supported everywhere",
        r"(?:^|[|;&]\s*)ls\s": "Avoid using ls; use shell globs or find instead",
        # Plain `echo` is portable; only these two forms differ across shells.
        r"(?<![\w-])echo\s+-[neE]": (
            "echo -n/-e is not portable (dash and zsh differ); use printf instead"
        ),
        r"(?<![\w-])echo\s[^|;&]*\\": (
            "dash and zsh interpret backslash escapes in echo, bash does not; "
            "use printf instead"
        ),
    }
    violations = {}
    for cmd, reason in banned_commands.items():
        if re.search(rf"(?<![\w-]){re.escape(cmd)}(?![\w-])", cmd_script):
            violations[cmd] = reason
    for frag, reason in banned_substrings.items():
        if frag in cmd_script:
            violations[frag] = reason
    for pattern, reason in banned_commands_regex.items():
        if re.search(pattern, cmd_script):
            violations[pattern] = reason
    return violations
