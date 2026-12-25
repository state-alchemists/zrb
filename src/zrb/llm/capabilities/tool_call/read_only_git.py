"""Whether a `git` call only reads.

Git's read subcommands still take options that write a file (`diff -o`,
`log --output=`), hand the output to a program (`grep -O`, `--open-files-in-pager`)
or run one (`--ext-diff`, `--textconv`, `-c core.pager=...`). Instead of listing
those, each subcommand here declares the few options it accepts, and anything
else — `-o`, `--output`, `--ext-diff`, `--exec`, an abbreviation, a config
override before the subcommand — makes the call not read-only. The sets are kept
small on purpose: a lookup that needs a rarer option is simply not batched.

`-o` is not banned as a letter but as a missing entry: `ls-files -o` lists
untracked files and is on its own list, `diff -o` is on none.
"""

from __future__ import annotations

from collections.abc import Callable

from zrb.llm.capabilities.tool_call.read_only_options import (
    OptionSpec,
    ScannedWords,
    option_spec,
    scan_options,
)

_DIGITS = "0123456789"
# Options before the subcommand that change nothing about what it does.
_GLOBAL_FLAGS = frozenset({"--no-pager", "-P", "--no-optional-locks"})
_GLOBAL_PREFIXES = ("--git-dir=", "--work-tree=")

_DIFF = option_spec(
    short_flags="pusRbwBMCaczq" + _DIGITS,
    short_values="USG",
    long_flags=(
        "stat shortstat numstat dirstat name-only name-status summary patch "
        "no-patch patch-with-stat raw cached staged no-color color no-ext-diff "
        "no-textconv word-diff color-words minimal patience histogram "
        "ignore-space-change ignore-all-space ignore-blank-lines "
        "ignore-space-at-eol check compact-summary relative diff-filter "
        "find-renames find-copies no-renames text full-index abbrev unified "
        "function-context merge-base quiet exit-code ignore-submodules "
        "src-prefix dst-prefix no-prefix"
    ),
)
_LOG = _DIFF.merged_with(
    option_spec(
        short_flags="iEFPgmtr",
        short_values="nL",
        long_flags=(
            "oneline graph decorate no-decorate abbrev-commit no-abbrev-commit "
            "pretty format date relative-date author committer grep all-match "
            "invert-grep regexp-ignore-case extended-regexp fixed-strings "
            "perl-regexp since until after before max-count skip max-parents "
            "min-parents merges no-merges first-parent all branches tags "
            "remotes reverse follow full-history simplify-by-decoration "
            "ancestry-path date-order author-date-order topo-order children "
            "parents left-right cherry cherry-pick cherry-mark boundary "
            "walk-reflogs no-walk source use-mailmap no-mailmap show-notes "
            "no-notes notes count left-only right-only diff-merges cc"
        ),
    )
)
_GREP = option_spec(
    short_flags="nIiwvlLchHpqEFPazW",
    short_values="eABC",
    long_flags=(
        "cached untracked exclude-standard line-number column count "
        "files-with-matches name-only files-without-match no-color color "
        "heading break full-name show-function function-context ignore-case "
        "word-regexp invert-match fixed-strings extended-regexp perl-regexp "
        "basic-regexp text and or not all-match max-depth null quiet threads "
        "context after-context before-context no-textconv"
    ),
)
_STATUS = option_spec(
    short_flags="sbvzu",
    long_flags=(
        "short branch porcelain long ignored untracked-files no-renames "
        "show-stash ahead-behind no-ahead-behind renames column no-column "
        "verbose ignore-submodules"
    ),
)
_BLAME = option_spec(
    short_flags="wlstpefnbMC" + _DIGITS,
    short_values="L",
    long_flags=(
        "porcelain line-porcelain incremental show-email show-name show-number "
        "show-stats root abbrev date first-parent minimal reverse contents "
        "color-lines color-by-age"
    ),
)
_REV_PARSE = option_spec(
    short_flags="q",
    long_flags=(
        "show-toplevel git-dir abbrev-ref short verify is-inside-work-tree "
        "is-inside-git-dir show-prefix show-cdup absolute-git-dir "
        "git-common-dir symbolic symbolic-full-name is-bare-repository "
        "show-superproject-working-tree quiet git-path local-env-vars "
        "branches tags remotes all"
    ),
)
_REV_LIST = _LOG.merged_with(option_spec(long_flags="count parents left-right"))
_LS_FILES = option_spec(
    short_flags="cdmoiskzvtfu",
    long_flags=(
        "cached deleted modified others ignored stage unmerged killed "
        "exclude-standard error-unmatch eol deduplicate full-name abbrev "
        "directory no-empty-directory"
    ),
)
_LS_TREE = option_spec(
    short_flags="rdtlz",
    long_flags="name-only name-status long full-name full-tree abbrev object-only",
)
_DESCRIBE = option_spec(
    long_flags=(
        "tags always abbrev long contains match exact-match first-parent all "
        "candidates"
    ),
)
_SHORTLOG = _LOG.merged_with(
    option_spec(
        short_flags="nsec",
        long_flags="numbered summary email committer group format",
    )
)
_CAT_FILE = option_spec(short_flags="tpse")
_DIFF_TREE = _DIFF.merged_with(
    option_spec(
        short_flags="r",
        long_flags="no-commit-id root pretty oneline abbrev",
    )
)
_MERGE_BASE = option_spec(
    short_flags="a",
    long_flags="is-ancestor octopus all fork-point independent",
)
_SHOW_REF = option_spec(
    short_flags="dsq",
    long_flags="heads tags verify hash head abbrev dereference quiet",
)
_NAME_REV = option_spec(
    long_flags="name-only tags all refs no-undefined always",
)
_BRANCH = option_spec(
    short_flags="arlvi",
    long_flags=(
        "list all remotes verbose merged no-merged contains no-contains "
        "points-at show-current sort format column no-column color no-color "
        "abbrev no-abbrev ignore-case omit-empty"
    ),
)
_TAG = option_spec(
    short_flags="lni" + _DIGITS,
    long_flags=(
        "list contains no-contains points-at merged no-merged sort format "
        "column no-column color no-color ignore-case omit-empty"
    ),
)
_REMOTE_SHOW = option_spec(short_flags="n", long_flags="all push")
_WORKTREE_LIST = option_spec(short_flags="vz", long_flags="porcelain verbose")
_CONFIG = option_spec(
    short_flags="lz",
    long_flags=(
        "get get-all get-regexp list local global system worktree show-origin "
        "show-scope name-only null includes no-includes"
    ),
)

_SPECS: dict[str, OptionSpec] = {
    "status": _STATUS,
    "log": _LOG,
    "diff": _DIFF,
    "show": _LOG,
    "blame": _BLAME,
    "rev-parse": _REV_PARSE,
    "rev-list": _REV_LIST,
    "ls-files": _LS_FILES,
    "ls-tree": _LS_TREE,
    "grep": _GREP,
    "describe": _DESCRIBE,
    "shortlog": _SHORTLOG,
    "cat-file": _CAT_FILE,
    "diff-tree": _DIFF_TREE,
    "merge-base": _MERGE_BASE,
    "show-ref": _SHOW_REF,
    "name-rev": _NAME_REV,
}
_LISTING_OPTIONS = (
    "-l",
    "--list",
    "--merged",
    "--no-merged",
    "--contains",
    "--no-contains",
    "--points-at",
    "--show-current",
)
_CONFIG_READ_OPTIONS = ("--get", "--get-all", "--get-regexp", "--list", "-l")


def is_read_only_git(words: list[str]) -> bool:
    """Whether the arguments *words* of a `git` call are a read, option by option."""
    parsed = _split_git_words(words)
    if parsed is None:
        return False
    subcommand, rest = parsed
    spec = _SPECS.get(subcommand)
    if spec is not None:
        return scan_options(rest, spec) is not None
    check = _CHECKS.get(subcommand)
    return check is not None and check(rest)


def _split_git_words(words: list[str]) -> tuple[str, list[str]] | None:
    """The subcommand and its words, past the global options that change nothing.

    `-c` (a config override) and every other global option is not on the list.
    """
    index = 0
    while index < len(words) and words[index].startswith("-"):
        option = words[index]
        if option == "-C" and index + 1 < len(words):
            index += 2
        elif option in _GLOBAL_FLAGS or option.startswith(_GLOBAL_PREFIXES):
            index += 1
        else:
            return None
    if index >= len(words):
        return None
    return words[index], words[index + 1 :]


def _is_listing(spec: OptionSpec, rest: list[str]) -> bool:
    """`branch`/`tag` as a listing: a name is only a pattern when a listing option is given."""
    scanned = scan_options(rest, spec)
    if scanned is None:
        return False
    return not scanned.positionals or scanned.has_option(*_LISTING_OPTIONS)


def _is_read_only_remote(rest: list[str]) -> bool:
    if rest in ([], ["-v"], ["--verbose"]):
        return True
    return rest[0] in ("show", "get-url") and (
        scan_options(rest[1:], _REMOTE_SHOW) is not None
    )


def _is_read_only_config(rest: list[str]) -> bool:
    scanned: ScannedWords | None = scan_options(rest, _CONFIG)
    return scanned is not None and scanned.has_option(*_CONFIG_READ_OPTIONS)


def _is_read_only_stash(rest: list[str]) -> bool:
    return rest[:1] in (["list"], ["show"]) and scan_options(rest[1:], _LOG) is not None


def _is_read_only_worktree(rest: list[str]) -> bool:
    return rest[:1] == ["list"] and scan_options(rest[1:], _WORKTREE_LIST) is not None


_CHECKS: dict[str, Callable[[list[str]], bool]] = {
    "branch": lambda rest: _is_listing(_BRANCH, rest),
    "tag": lambda rest: _is_listing(_TAG, rest),
    "remote": _is_read_only_remote,
    "stash": _is_read_only_stash,
    "worktree": _is_read_only_worktree,
    "config": _is_read_only_config,
}
"""Subcommands that read or write by their arguments, each with its own check."""
