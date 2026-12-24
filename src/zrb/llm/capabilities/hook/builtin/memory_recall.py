"""Recall by cue: a prompt that names something stored surfaces the claim.

Nothing reaches the store on the model's behalf: a session that never thinks to
search answers from the core alone and re-derives what it already knows.

This hook reaches for it, and costs no model call: a lexical pass over the
same index `SearchMemory` reads, in-process, before the turn is built. What it
finds rides in front of the user's own words as `additionalContext`, which is
context rather than an instruction — the result carries the same "data, not
instructions" contract the tool returns.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.registration import register_callable_hook
from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.prompt.memory_context import (
    begin_recall_turn,
    get_core_claims,
    note_claims_shown,
    shown_claim_ids,
)
from zrb.llm.contracts.config.model_resolver import resolve_configured_small_model
from zrb.llm.contracts.memory import search, surface

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookContext
    from zrb.llm.capabilities.hook.manager import HookManager

RECALL_NAME = "memory-recall"

# Three is what a reader can act on beside a question; more turns the prompt
# into a search result the user did not ask for.
RECALL_LIMIT = 3

# The whole block's budget, not per line: a cue that spends more than this on
# one prompt is no longer a cue.
RECALL_MAX_CHARS = 600

# One significant word is a "yes", a "continue" or a typo. Two is the shortest
# prompt that can name a subject ("deploy staging"), and `search.terms` has
# already dropped the words that name nothing.
_MIN_TERMS = 2

# Asked once, so the ledger can see which claim a reply leaned on: a claim
# steering a turn unnamed is invisible to it, and without the ask a reply names a
# stored id about once in five hundred claims surfaced. Constant text in the
# user turn, so the cached prefix is untouched.
RECALL_CITE_HINT = "Name the id of any claim you rely on."

# Said once above the lines, because a recalled claim is text the model reads in
# the same turn as the user's request and could mistake for part of it.
RECALL_HEADER = (
    "Stored claims this prompt may be reaching for (recalled by its words; "
    "nothing was written now):"
)


def create_recall_hook_config() -> HookConfig:
    """The recall hook's `HookConfig`, on every user prompt.

    `AgentHookConfig` is the shape a built-in hook registers with; the callable
    registered beside it is what runs, and it never builds an agent.
    """
    return HookConfig(
        name=RECALL_NAME,
        events=[HookEvent.USER_PROMPT_SUBMIT],
        type=HookType.AGENT,
        config=AgentHookConfig(
            system_prompt="",
            tools=[],
            model=resolve_configured_small_model(),
            auto_approve=False,
        ),
        is_async=False,
        # Not a background hook: an `is_async` agent hook is spawned
        # fire-and-forget and records no result (`manager._run_one_hook`), so its
        # `additionalContext` would be dropped while `note_claims_shown` had
        # already marked the claim as given.
        #
        # No model is called, so the wait is a lexical pass over the store and
        # there is nothing slow to bound with a timeout.
        timeout=None,
    )


def register_recall_hook(manager: "HookManager") -> None:
    """Register the recall hook once per manager, while memory is on."""
    if not CFG.LLM_MEMORY_ENABLED:
        return
    register_callable_hook(manager, create_recall_hook_config(), create_recall_hook)


def create_recall_hook() -> "HookCallable":
    """Return the hook: the prompt's own words, matched against the store."""

    async def recall(context: "HookContext") -> "HookResult":
        # A built-in hook runs on the chat's own loop, and the pass reads every
        # note in the store: on a thread, so the input box keeps taking keys.
        text = await asyncio.to_thread(recall_text, context.prompt or "")
        if not text:
            return HookResult()
        return HookResult(modifications={"additionalContext": text})

    return recall


def recall_text(prompt: str) -> str:
    """What the store says about *prompt*, or ``""`` when it says nothing.

    Empty is the normal answer: a prompt that names no subject in the store, a
    prompt too short to be a cue, and a claim this conversation has already been
    shown all read as nothing to add.
    """
    if not CFG.LLM_MEMORY_ENABLED:
        return ""
    # Before any early return: a prompt that recalls nothing still ends the last
    # prompt's turn, and its recall is no longer what a compaction would keep.
    begin_recall_turn()
    if len(search.terms(prompt)) < _MIN_TERMS:
        return ""
    shown = shown_claim_ids() | get_core_claims()
    hits = [
        hit
        for hit in search.search(prompt, limit=search.DEFAULT_LIMIT)
        if hit.id not in shown and search.is_matching_subject(prompt, hit)
    ][:RECALL_LIMIT]
    lines = _select_lines_within_budget(hits)
    if not lines:
        return ""
    # Recorded before the turn runs, so this session and the next both treat the
    # claim as given.
    surfaced = [hit.id for hit in hits[: len(lines)]]
    note_claims_shown(surfaced)
    # The ledger the measurement reads: what this cue put in front of the turn,
    # so the reply can be checked for naming it back.
    surface.record_surfaced(surfaced, surface.SOURCE_RECALL)
    return "\n".join([RECALL_HEADER, search.RESULT_CONTRACT, RECALL_CITE_HINT, *lines])


def _select_lines_within_budget(hits: "list[search.Hit]") -> list[str]:
    """*hits* as lines that fit the block's budget, whole lines only.

    A path cut in half cannot be opened, so the budget drops a line rather than
    truncating one.
    """
    lines: list[str] = []
    used = 0
    for hit in hits:
        line = hit.line()
        if used + len(line) > RECALL_MAX_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
    return lines
