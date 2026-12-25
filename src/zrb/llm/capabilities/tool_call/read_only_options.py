"""Option scanning for the read-only classifier: an option is accepted only if listed.

A blocklist of "options that write" is a list nobody can finish: `-o`, `--output`,
`-XPOST`, `-ftitle=x`, `--method=POST` and the next spelling all had to be found
one review at a time. The scanner inverts that. A command family declares the
options it accepts (`OptionSpec`); `scan_options` walks the words, understands
clusters (`-vv`), attached values (`-U3`, `-XPOST`) and `--name=value`, and
returns ``None`` at the first option it was not told about, so an unknown option
is never read-only. A positional word that the shell would expand (`$X`, `{a,b}`)
is refused too, because it can turn into an option after the scan.
"""

from __future__ import annotations

from dataclasses import dataclass

_EXPANDED_PREFIXES = ("$", "{")

Option = tuple[str, str | None]


@dataclass(frozen=True)
class OptionSpec:
    """The options a command family accepts.

    A short letter in `short_flags` takes nothing, so `-vv` and `-U3` (a flag
    letter followed by digit flags) are clusters. A letter in `short_values`
    takes a value: the rest of its word, else the next word. Letters whose
    value is optional and attached (`-M50`) belong in `short_flags`, never in
    `short_values`: taking the next word would hide the option that follows.
    """

    short_flags: str = ""
    short_values: str = ""
    long_flags: frozenset[str] = frozenset()
    long_values: frozenset[str] = frozenset()

    def merged_with(self, other: OptionSpec) -> OptionSpec:
        return OptionSpec(
            self.short_flags + other.short_flags,
            self.short_values + other.short_values,
            self.long_flags | other.long_flags,
            self.long_values | other.long_values,
        )


def option_spec(
    short_flags: str = "",
    short_values: str = "",
    long_flags: str = "",
    long_values: str = "",
) -> OptionSpec:
    """An `OptionSpec` whose long options are written as space-separated names without `--`."""
    return OptionSpec(
        short_flags,
        short_values,
        frozenset(f"--{name}" for name in long_flags.split()),
        frozenset(f"--{name}" for name in long_values.split()),
    )


@dataclass(frozen=True)
class ScannedWords:
    """The options found, as (name, value) pairs, and the positional words."""

    options: tuple[Option, ...]
    positionals: tuple[str, ...]

    def has_option(self, *names: str) -> bool:
        return any(name in names for name, _ in self.options)


def scan_options(words: list[str], spec: OptionSpec) -> ScannedWords | None:
    """The options and positionals of *words*, or ``None`` if any option is not in *spec*."""
    options: list[Option] = []
    positionals: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if word == "--":
            positionals.extend(words[index:])
            break
        if not word.startswith("-") or word == "-":
            positionals.append(word)
            continue
        scanned = _scan_option(word, words, index, spec)
        if scanned is None:
            return None
        found, index = scanned
        options.extend(found)
    if any(word.startswith(_EXPANDED_PREFIXES) for word in positionals):
        return None
    return ScannedWords(tuple(options), tuple(positionals))


def _scan_option(
    word: str, words: list[str], index: int, spec: OptionSpec
) -> tuple[list[Option], int] | None:
    if word.startswith("--"):
        return _scan_long(word, words, index, spec)
    return _scan_cluster(word, words, index, spec)


def _scan_long(
    word: str, words: list[str], index: int, spec: OptionSpec
) -> tuple[list[Option], int] | None:
    name, has_value, value = word.partition("=")
    if name in spec.long_values:
        if has_value:
            return [(name, value)], index
        if index < len(words):
            return [(name, words[index])], index + 1
        return None
    if name in spec.long_flags:
        return [(name, value if has_value else None)], index
    return None


def _scan_cluster(
    word: str, words: list[str], index: int, spec: OptionSpec
) -> tuple[list[Option], int] | None:
    found: list[Option] = []
    for position, letter in enumerate(word[1:], start=2):
        if letter in spec.short_flags:
            found.append((f"-{letter}", None))
        elif letter in spec.short_values:
            attached = word[position:]
            if attached:
                return found + [(f"-{letter}", attached)], index
            if index < len(words):
                return found + [(f"-{letter}", words[index])], index + 1
            return None
        else:
            return None
    return found, index
