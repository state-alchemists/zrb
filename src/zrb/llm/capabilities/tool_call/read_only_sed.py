"""Whether a `sed` call only filters its input.

`sed` hides writes and execution inside its script: `w`/`W` write a file, `r`/`R`
read one into the output, and `e` — a command, or the flag of `s///e` — runs the
pattern space as a shell command. A pattern match cannot tell those from the same
letters inside a regex or a replacement, so this module parses the script instead
and accepts only what it fully understands: the flags that change no file, the
addresses, and the commands that print or edit the buffer. In-place editing
(`-i`), a script file (`-f`) and every command or flag not listed, `e`, `w`, `r`
among them, make the call not read-only.
"""

from __future__ import annotations

_SHORT_FLAGS = frozenset("nErsuzb")
_LONG_FLAGS = frozenset(
    {
        "--quiet",
        "--silent",
        "--regexp-extended",
        "--separate",
        "--null-data",
        "--posix",
        "--sandbox",
        "--unbuffered",
        "--binary",
    }
)
_PLAIN_COMMANDS = frozenset("pdDnNgGhHxPlqQ=")
_SUBSTITUTION_FLAGS = frozenset("gpiImM0123456789")
_SKIPPED = frozenset(" \t\n;{}")


def is_read_only_sed(words: list[str]) -> bool:
    """Whether the arguments *words* of a `sed` call only filter their input."""
    scripts = _scripts(words)
    if not scripts:
        return False
    return all(_is_read_only_script(script) for script in scripts)


def _scripts(words: list[str]) -> list[str] | None:
    """The scripts of a `sed` call, or None when a flag is not known harmless."""
    scripts: list[str] = []
    positional: list[str] = []
    rest = list(words)
    while rest:
        word = rest.pop(0)
        if word == "--":
            positional.extend(rest)
            break
        if word.startswith("-") and len(word) > 1:
            script = _option_script(word, rest)
            if script is None:
                return None
            scripts.extend(script)
        else:
            positional.append(word)
    return scripts or positional[:1]


def _option_script(option: str, rest: list[str]) -> list[str] | None:
    """The scripts *option* carries (consuming the next word of *rest* if it is
    the script), [] for a harmless flag, None for any other option."""
    if option.startswith("--"):
        name, has_value, value = option.partition("=")
        if name != "--expression":
            return [] if option in _LONG_FLAGS else None
        if has_value:
            return [value]
        return [rest.pop(0)] if rest else None
    flags, has_script, attached = option[1:].partition("e")
    if not set(flags) <= _SHORT_FLAGS:
        return None
    if not has_script:
        return []
    if attached:
        return [attached]
    return [rest.pop(0)] if rest else None


def _is_read_only_script(script: str) -> bool:
    """Whether every command of *script* is one that only prints or edits the buffer."""
    position: int | None = 0
    while position is not None:
        position = _skip_separators(script, position)
        if position >= len(script):
            return True
        position = _skip_address(script, position)
        position = _skip_command(script, position)
    return False


def _skip_separators(script: str, index: int) -> int:
    while index < len(script) and script[index] in _SKIPPED:
        index += 1
    return index


def _skip_address(script: str, index: int | None) -> int | None:
    """Past the address (one or a range) and any `!` that precede a command."""
    if index is None:
        return None
    index = _skip_one_address(script, index)
    if index is not None and script[index : index + 1] == ",":
        index = _skip_one_address(script, index + 1)
    while index is not None and script[index : index + 1] in (" ", "!"):
        index += 1
    return index


def _skip_one_address(script: str, index: int) -> int | None:
    """Past one address (`3`, `$`, `/re/`, `\\,re,`, `1~2`, `+3`), or *index* if none."""
    char = script[index : index + 1]
    if char in ("+", "~") or char.isdigit():
        index = _skip_digits(script, index + 1)
        if char.isdigit() and script[index : index + 1] == "~":
            index = _skip_digits(script, index + 1)
        return index
    if char == "$":
        return index + 1
    if char == "/" or (char == "\\" and index + 1 < len(script)):
        delimiter_at = index + (char == "\\")
        end = _skip_delimited(script, delimiter_at + 1, script[delimiter_at])
        while end is not None and script[end : end + 1] in ("I", "M"):
            end += 1
        return end
    return index


def _skip_digits(script: str, index: int) -> int:
    while script[index : index + 1].isdigit():
        index += 1
    return index


def _skip_delimited(script: str, index: int, delimiter: str) -> int | None:
    """Past the next unescaped *delimiter*, None if there is none on this line."""
    while index < len(script):
        char = script[index]
        if char == "\\":
            index += 2
        elif char == delimiter:
            return index + 1
        elif char == "\n":
            return None
        else:
            index += 1
    return None


def _skip_command(script: str, index: int | None) -> int | None:
    """Past one allowed command and its arguments, None if it is not allowed."""
    if index is None or index >= len(script):
        return None
    command, index = script[index], index + 1
    if command == "{":
        return index
    if command == "s":
        end = _skip_substitution(script, index)
    elif command == "y":
        end = _skip_transliteration(script, index)
    elif command in "bBtT:":
        end = _skip_label(script, index)
    elif command in _PLAIN_COMMANDS:
        end = _skip_exit_code(script, index) if command in "lqQ" else index
    else:
        return None
    return _skip_command_end(script, end)


def _skip_exit_code(script: str, index: int) -> int:
    """Past the optional number of `l`, `q` and `Q`."""
    while script[index : index + 1] == " ":
        index += 1
    return _skip_digits(script, index)


def _skip_label(script: str, index: int) -> int:
    while script[index : index + 1] == " ":
        index += 1
    while script[index : index + 1] and (
        script[index].isalnum() or script[index] in "_.-"
    ):
        index += 1
    return index


def _skip_substitution(script: str, index: int) -> int | None:
    """Past `s/re/replacement/flags`; an `e` or `w` flag is left unconsumed."""
    end = _skip_two_parts(script, index)
    while end is not None and script[end : end + 1] in _SUBSTITUTION_FLAGS:
        end += 1
    return end


def _skip_transliteration(script: str, index: int) -> int | None:
    """Past `y/source/target/`."""
    return _skip_two_parts(script, index)


def _skip_two_parts(script: str, index: int) -> int | None:
    """Past the two delimited parts that follow `s` or `y`."""
    delimiter = script[index : index + 1]
    if delimiter in ("", "\n", "\\"):
        return None
    end = _skip_delimited(script, index + 1, delimiter)
    return None if end is None else _skip_delimited(script, end, delimiter)


def _skip_command_end(script: str, index: int | None) -> int | None:
    """*index* when a command ends there (`;`, `}`, newline, end), else None."""
    if index is None:
        return None
    while script[index : index + 1] in (" ", "\t"):
        index += 1
    if index >= len(script) or script[index] in ";}\n":
        return index
    return None
