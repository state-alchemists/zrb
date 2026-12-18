"""Converting values and names into the shapes zrb's task names and settings take.

The case conversions, the true/false vocabulary a setting accepts, a
filename-safe form, stringification that keeps a dict or list readable, and the
quoting a copied command needs on POSIX and on Windows.
"""

import json
import os
import re
import shlex
import subprocess
from typing import Any

NON_ALPHA_NUM = re.compile(r"[^a-zA-Z0-9]+")
TRUE_STRS = ["true", "1", "yes", "y", "active", "on", "okay", "ok"]
FALSE_STRS = ["false", "0", "no", "n", "inactive", "off"]


def double_quote(input_string: str) -> str:
    """`input_string` wrapped in double quotes, with existing backslashes
    and double quotes escaped."""
    escaped_string = re.sub(r'([\\"])', r"\\\1", input_string)
    return f'"{escaped_string}"'


def shell_quote(value: str) -> str:
    """Quote *value* so that a command a reader copies runs it as one argument.

    A POSIX shell gets `shlex.quote`. Windows gets the quoting its C runtime
    parses, because `shlex`'s single quotes mean nothing to `cmd` or PowerShell.
    """
    if os.name == "nt":
        return subprocess.list2cmdline([value])
    return shlex.quote(value)


def to_boolean(text: str) -> bool:
    """Recognizes common true/false strings (case-insensitive); raises
    `ValueError` for anything else."""
    if text.lower() in TRUE_STRS:
        return True
    if text.lower() in FALSE_STRS:
        return False
    raise ValueError(f'Cannot infer boolean value from "{text}"')


def to_camel_case(text: str | None) -> str:
    text = str(text) if text is not None else ""
    pascal = to_pascal_case(text)
    if len(pascal) == 0:
        return pascal
    return pascal[0].lower() + pascal[1:]


def to_pascal_case(text: str | None) -> str:
    text = str(text) if text is not None else ""
    text = _to_alphanum(text)
    return "".join(
        [x.lower().capitalize() for x in _to_space_separated(text).split(" ")]
    )


def to_kebab_case(text: str | None) -> str:
    text = str(text) if text is not None else ""
    text = _to_alphanum(text)
    return "-".join([x.lower() for x in _to_space_separated(text).split(" ")])


def to_safe_filename(text: str) -> str:
    """Every character other than letters, digits, `-`, and `_` replaced with `_`."""
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in text)


def to_snake_case(text: str | None) -> str:
    text = str(text) if text is not None else ""
    text = _to_alphanum(text)
    return "_".join([x.lower() for x in _to_space_separated(text).split(" ")])


def to_human_case(text: str | None) -> str:
    text = str(text) if text is not None else ""
    return " ".join(
        [
            x.lower() if x.upper() != x else x
            for x in _to_space_separated(text).split(" ")
        ]
    )


def to_string(value: Any) -> str:
    """
    Convert any value to a string, safely handling dictionaries and lists via JSON.
    """
    if isinstance(value, (dict, list)):

        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _to_alphanum(text: str) -> str:
    """Non-alphanumeric characters replaced by spaces."""
    return NON_ALPHA_NUM.sub(" ", text)


def _to_space_separated(text: str) -> str:
    """Splits on `-`/`_` separators and on camelCase/PascalCase boundaries."""
    text = text.replace("-", " ").replace("_", " ")
    parts = text.split(" ")
    new_parts = []
    for part in parts:
        new_part = ""
        for char_index, char in enumerate(part):
            is_first = char_index == 0
            is_last = char_index == len(part) - 1
            previous_char = part[char_index - 1] if not is_first else ""
            next_char = part[char_index + 1] if not is_last else ""
            if (
                char.isupper()
                and char != " "
                and (
                    (not is_last and next_char.islower())
                    or (not is_first and previous_char.islower())
                )
            ):
                new_part += " " + char
                continue
            new_part += char
        new_part = new_part.strip(" ")
        if new_part != "":
            new_parts.append(new_part)
    return " ".join(new_parts).strip(" ")
