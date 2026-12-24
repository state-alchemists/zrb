"""The `<state_snapshot>` text: its shape, its repair, and its shrinking."""

import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.config.model_resolver import resolve_configured_small_model
from zrb.llm.contracts.shared.usage_log import UsageTotals
from zrb.llm.engine.summarizer.text_summarizer import (
    summarize_short_text,
    summarize_text_plain,
)

if TYPE_CHECKING:
    from pydantic_ai import Agent

SNAPSHOT_SECTIONS = (
    "where_we_are",
    "now",
    "next",
    "open_questions",
    "done",
    "decisions",
    "landmines",
    "constraints",
    "files",
    "active_skills",
)
"""Every section the summarizer prompt asks for, in the order it asks for them.

`test/llm/engine/summarizer/test_summary_schema_contract.py` reads the prompt file and
fails when this tuple and its schema disagree, because a section the prompt
asks for but nothing validates (or the reverse) is invisible drift.
"""
SNAPSHOT_DROP_ORDER = ("active_skills", "files", "done", "landmines", "decisions")
"""Sections a snapshot gives up, in order, when it has to get smaller.

What resumes the work is the last thing to go: where the world stands, what was
in flight, what comes next and what is still being waited on are never dropped.
The skill names are rebuilt by the re-attach pass, a file list is one grep
away, finished work is in the git log, and a decision keeps its ADR pointer
longer than either.
"""
_SNAPSHOT_CLOSING_TAG = "</state_snapshot>"


def find_snapshot_problem(summary_text: str) -> str:
    """What is wrong with *summary_text* as a snapshot, or "" when nothing is.

    One reading of the shape, used twice: to decide whether to ask the model
    again, and to say what is wrong when the answer still is not a snapshot.
    The two must agree, or the retry is asked for a fault the check does not
    report.
    """
    if (
        "<state_snapshot>" not in summary_text
        or _SNAPSHOT_CLOSING_TAG not in summary_text
    ):
        return "it holds no <state_snapshot> block"
    missing = [
        section
        for section in SNAPSHOT_SECTIONS
        if f"<{section}>" not in summary_text or f"</{section}>" not in summary_text
    ]
    if missing:
        return "it is missing " + ", ".join(f"<{section}>" for section in missing)
    return ""


def truncate_snapshot(
    text: str, limiter: "LLMLimiter", cap: int, size: "Callable[[str], int]"
) -> str:
    """Make the snapshot fit, losing whole sections before it loses words.

    A plain token cut severs a section mid-word wherever it lands, and the
    sections after the cut are gone outright. So the least durable sections go
    whole first (`SNAPSHOT_DROP_ORDER`), and only then is what remains cut, with
    the closing tag put back so the block stays readable.

    A token count is not additive across a concatenation either: the same words
    tokenize differently once the framing and the notes sit around them, so
    every pass measures the block again and takes what is left of the overflow
    off the next cut. `keep` only falls, so the loop terminates.
    """
    for section in SNAPSHOT_DROP_ORDER:
        if size(text) <= cap:
            return text
        text = _without_section(text, section)
    if size(text) <= cap:
        return text
    has_closing = _SNAPSHOT_CLOSING_TAG in text
    body = text[: text.rfind(_SNAPSHOT_CLOSING_TAG)] if has_closing else text
    keep = max(0, limiter.count_tokens(text) - (size(text) - cap))
    while keep > 0:
        candidate = limiter.truncate_text(body, keep).rstrip()
        if has_closing:
            candidate = f"{candidate}\n{_SNAPSHOT_CLOSING_TAG}"
        overflow = size(candidate) - cap
        if overflow <= 0:
            return candidate
        keep = max(0, keep - overflow)
    return _SNAPSHOT_CLOSING_TAG if has_closing else ""


async def shorten_summary(
    summary_text: str,
    agent: "Agent[None, str]",
    limiter: "LLMLimiter",
    conversational_token_threshold: int,
    cap: int,
    spent: "UsageTotals | None" = None,
) -> str:
    """Ask the summarizer for the same snapshot in fewer than *cap* tokens."""
    prompt = (
        f"Rewrite this <state_snapshot> to fit under {cap} tokens. Keep every "
        "section it has, and keep <where_we_are>, <now>, <next> and "
        "<open_questions> intact: shrink the record instead — finished work, "
        "superseded decisions, files that are one grep away. Output only the "
        "<state_snapshot> block.\n\n"
        f"{summary_text}"
    )
    shortened = await summarize_text_plain(
        prompt, agent, limiter, conversational_token_threshold, spent
    )
    return shortened.strip() or summary_text


async def rewrite_malformed_snapshot(
    summary_text: str,
    problem: str,
    agent: "Agent[None, str]",
    limiter: "LLMLimiter",
    conversational_token_threshold: int,
    spent: "UsageTotals | None" = None,
) -> str:
    """Ask once for the same answer as a `<state_snapshot>` block.

    *problem* is what `find_snapshot_problem` found, said to the model in its
    own terms: naming the missing sections is cheaper than restating the schema,
    and it is the one thing the model cannot infer from its own reply. The reply
    is kept as the conversation, not as a snapshot, so the prompt says outright
    not to answer it.

    One call, never the chunking entry point: the prompt opens with an
    instruction, and a text long enough to be chunked would have that
    instruction summarised with the first piece.

    The reply goes whole or not at all: cutting it drops whatever sat in the
    middle, and the snapshot written from what is left would be accepted as the
    handoff while missing it. So the request is measured against the window of
    the model that will answer, less the answer itself
    (`conversational_token_threshold`) and the agent's own system prompt. When
    instruction and reply together do not fit what is left, the retry is skipped
    ("" is returned) and the caller keeps the reply it already has.
    """
    instruction = (
        "Your previous reply cannot be used as the conversation's state "
        f"snapshot: {problem}. Rewrite it as exactly one <state_snapshot> block "
        "holding every section of the Output Schema: "
        f"{', '.join(f'<{section}>' for section in SNAPSHOT_SECTIONS)}. Keep the "
        "facts your reply already established, and output nothing outside the "
        "block — it is a set of notes for the agent that takes over, not a reply "
        "to the conversation."
    )
    request = f"{instruction}\n\n{summary_text}"
    model = getattr(agent, "model", None) or resolve_configured_small_model()
    window = limiter.get_effective_context_window(model)
    room = (
        window
        - conversational_token_threshold
        - await count_agent_prompt_tokens(agent, limiter)
    )
    if room <= 0 or limiter.count_tokens(request) > room:
        return ""
    rewritten = await summarize_short_text(
        request, agent, limiter, conversational_token_threshold, spent
    )
    return rewritten.strip()


async def count_agent_prompt_tokens(
    agent: "Agent[None, str]", limiter: "LLMLimiter"
) -> int:
    """What the agent's own instructions cost before the reply is added.

    A request holds the system prompt, the instruction, the reply and the
    answer. The runner reserves the same quantity before it fits a history, so a
    budget that forgets it lets through a request the provider refuses for
    length.
    """
    resolve: "Callable[[], object] | None" = getattr(agent, "system_prompt_parts", None)
    if resolve is None or not callable(resolve):
        return 0
    pending = resolve()
    # A stand-in agent answers with something that is not a coroutine; it
    # carries no instructions, which is what the empty sum says.
    if not inspect.isawaitable(pending):
        return 0
    parts = await pending
    return sum(
        limiter.count_tokens(str(getattr(part, "content", ""))) for part in parts
    )


def _without_section(text: str, section: str) -> str:
    """*text* without one whole `<section>…</section>` block, when it holds one."""
    opening, closing = f"<{section}>", f"</{section}>"
    start = text.find(opening)
    end = text.find(closing, start + len(opening)) if start >= 0 else -1
    if start < 0 or end < 0:
        return text
    return text[:start] + text[end + len(closing) :]
