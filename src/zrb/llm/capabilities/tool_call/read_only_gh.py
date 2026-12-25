"""Whether a `gh` call only looks something up.

Two shapes are accepted, each by an allowlist of options. A read verb
(`pr view`, `issue list`, `run view`, ...) takes the lookup options below; the
ones that open a browser, wait or print a token (`--web`, `--watch`,
`--show-token`) are not on the list. `gh api` is a read only as a GET: `-f`/`-F`
fields and `--input` turn it into a POST, and the method may be glued to its
flag (`-XPOST`, `--method=POST`), so the options are parsed rather than matched
and only a GET method with no field or input option passes.
"""

from __future__ import annotations

from zrb.llm.capabilities.tool_call.read_only_options import (
    OptionSpec,
    option_spec,
    scan_options,
)

_READ_VERBS = {
    "pr": frozenset({"view", "list", "diff", "checks", "status"}),
    "issue": frozenset({"view", "list", "status"}),
    "run": frozenset({"view", "list"}),
    "release": frozenset({"view", "list"}),
    "repo": frozenset({"view"}),
    "auth": frozenset({"status"}),
}
_LOOKUP_OPTIONS = option_spec(
    short_flags="cv",
    short_values="RqLsAalBHSbeu",
    long_flags=(
        "comments patch name-only verbose log log-failed exit-status required "
        "draft exclude-drafts exclude-pre-releases"
    ),
    long_values=(
        "json jq template repo state limit author assignee label base head "
        "search branch workflow event user commit app milestone color job "
        "attempt hostname created status"
    ),
)
_API_OPTIONS: OptionSpec = option_spec(
    short_flags="i",
    short_values="XHqtp",
    long_flags="paginate slurp include silent verbose",
    long_values="method header jq template cache hostname preview",
)
_METHOD_OPTIONS = ("-X", "--method")


def is_read_only_gh(words: list[str]) -> bool:
    """Whether the arguments *words* of a `gh` call are a lookup or a GET."""
    if not words:
        return False
    if words[0] == "api":
        return _is_get_request(words[1:])
    verbs = _READ_VERBS.get(words[0])
    if verbs is None or len(words) < 2 or words[1] not in verbs:
        return False
    return scan_options(words[2:], _LOOKUP_OPTIONS) is not None


def _is_get_request(words: list[str]) -> bool:
    scanned = scan_options(words, _API_OPTIONS)
    if scanned is None:
        return False
    return all(
        (value or "").upper() == "GET"
        for name, value in scanned.options
        if name in _METHOD_OPTIONS
    )
