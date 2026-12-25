"""Whether a `find` call only lists.

`find` runs commands (`-exec`, `-ok`), deletes (`-delete`) and writes files
(`-fprint`, `-fls`) through its own predicates, so this module accepts only the
predicates and options listed below. Any other word that starts with a dash makes
the call not read-only. A negative number (`-mtime -7`) is a value, not a
predicate.
"""

from __future__ import annotations

import re

_ALLOWED_PREDICATES = frozenset(
    """-H -L -P -name -iname -path -ipath -wholename -iwholename -regex -iregex
    -regextype -type -xtype -maxdepth -mindepth -depth -size -empty -mtime -mmin
    -atime -amin -ctime -cmin -newer -anewer -cnewer -perm -user -group -uid -gid
    -nouser -nogroup -links -inum -samefile -lname -ilname -readable -writable
    -executable -prune -print -print0 -printf -ls -quit -not -and -or -a -o
    -true -false -xdev -mount -follow -daystart -noleaf""".split()
)
_NEWER_PREDICATE = re.compile(r"-newer[aBcmt][aBcmt]$")
_NEGATIVE_NUMBER = re.compile(r"-\d")


def is_read_only_find(words: list[str]) -> bool:
    """Whether the arguments *words* of a `find` call use only listing predicates."""
    return all(_is_allowed_word(word) for word in words)


def _is_allowed_word(word: str) -> bool:
    if word.startswith(("$", "{")):
        return False  # the shell may expand it into a predicate nobody vetted
    if not word.startswith("-") or word == "-":
        return True
    return (
        word in _ALLOWED_PREDICATES
        or bool(_NEWER_PREDICATE.match(word))
        or bool(_NEGATIVE_NUMBER.match(word))
    )
