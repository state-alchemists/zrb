"""A belief written twice, under two ids: the check the id cannot make.

`Remember`'s one deduplication rule is the id — re-using one revises that claim.
That holds as long as the writer remembers the id it chose, and it fails the
moment the same sentence is written a second time under a second id. Both files
stay active, both render into the core, and the budget pays twice for one belief.

The rule is the narrowest one that is never wrong: two claims are one belief when
their words are the same words *in the same order*. Order is the whole point —
`Alice approves Bob` and `Bob approves Alice` hold the same three words and say
opposite things. So there is no threshold to tune and no score to argue about:
either the sentences read the same, or the writer is free to write the second
one. A paraphrase that shares no words is not caught, and costs a line.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from zrb.llm.contracts.memory.model import Fact

# A word: letters, digits, and the apostrophe inside a contraction, which is
# dropped so `isn't` and `isnt` are the same word.
_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)?")

# Words that cannot change what a claim asserts: articles and the copula. They
# are dropped so `Staging SSH is the port 2222.` and `Staging SSH is port 2222`
# are one sentence. Every preposition stays — `works with Bob` and `works for
# Bob` differ by one of these words and assert different things, and so do
# `before` and `after`, `under` and `over`. A word that can carry a relation is
# not filler.
_STOPWORDS = frozenset("""a am an are be been being is the was were""".split())


def _words(claim: str) -> tuple[str, ...]:
    """The words of *claim* that carry meaning, in the order they were written."""
    words = (match.group(0).replace("'", "") for match in _WORD.finditer(claim.lower()))
    return tuple(word for word in words if word not in _STOPWORDS)


def find_duplicate(claim: str, facts: Sequence[Fact]) -> Fact | None:
    """The stored fact that already says *claim* in the same words, or ``None``.

    *facts* is the store's active facts; a retired one is not a block on a
    belief that came back. The first match is returned: with an exact rule two
    matches say the same thing, so which one is named does not matter.
    """
    words = _words(claim)
    if not words:
        return None
    for fact in facts:
        if _words(fact.claim) == words:
            return fact
    return None
