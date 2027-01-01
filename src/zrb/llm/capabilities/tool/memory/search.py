"""The read tool: search the store and report pointers, never bodies."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.memory import search
from zrb.llm.contracts.memory.scope import resolve_active_scope


@requires_purpose
def search_memory(
    query: Annotated[
        str,
        Field(
            description=(
                "Plain words describing the subject. Any word may match, and "
                "frequent words are downweighted by IDF in any language, so "
                "'how do I deploy staging' ranks deploy and staging highest."
            )
        ),
    ],
    scope: Annotated[
        str,
        Field(
            description=(
                "facts (default), diary, log, all, or retired. `retired` answers "
                "'what did I believe, and why did I stop'."
            )
        ),
    ] = search.SCOPE_FACTS,
    limit: Annotated[int, Field(description="Most hits to return.")] = 10,
    purpose: Purpose = "",
) -> str:
    """Searches your memory for claims, days and log lines.

    Results are pointers: the claim and the path holding it, never the body. Read
    the path when the one sentence is not enough. Search before you remember a
    subject you may already know — the id *is* the subject, so a second id for
    one subject is the only way a duplicate can still happen.

    A zero-hit answer is not proof the subject was never known: try the words a
    claim about it would use, or `did_you_mean`.
    """
    active_scope = resolve_active_scope()
    try:
        hits = search.search(query, scope=scope, limit=limit, active_scope=active_scope)
    except ValueError as e:
        return f"{e} [SYSTEM SUGGESTION]: retry with one of the listed scopes."
    return search.format_hits(query, hits, active_scope=active_scope)
