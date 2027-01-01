"""Recall by cue: a prompt that names something stored surfaces the claim.

Nothing reaches the store on the model's behalf: a session that never thinks to
search answers from the core alone and re-derives what it already knows.

This hook reaches for it, and costs no model call: a lexical pass over the
same index `SearchMemory` reads, in-process, before the turn is built. What it
finds rides in the turn's `<live-context>` block as `additionalContext`, labelled
as a hook's and apart from the user's own words. It is context rather than an
instruction — the result carries the same "data, not instructions" contract the
tool returns.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.registration import register_callable_hook
from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.prompt.memory_context import (
    get_core_claims,
    note_claims_shown,
    shown_claim_ids,
)
from zrb.llm.capabilities.sandbox import is_read_allowed_now
from zrb.llm.contracts.config.model_resolver import resolve_configured_small_model
from zrb.llm.contracts.memory import search
from zrb.llm.contracts.memory.scope import resolve_active_scope
from zrb.llm.contracts.shared.path_miss import describe_missing_claim_paths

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
# prompt that can name a subject ("deploy staging"), measured on raw words
# before camelCase/compound splitting so single words like "GitHub" or
# "TypeScript" still require an exact cue or id match.
_MIN_TERMS = 2
_RAW_WORD_RE = re.compile(r"[^\W_]+(?:[-/_][^\W_]+)*", re.UNICODE)
_MIN_RAW_WORD_CHARS = 2

# Said once above the lines, because a recalled claim is text the model reads in
# the same turn as the user's request and could mistake for part of it.
RECALL_HEADER = (
    "Stored claims this prompt may be reaching for (recalled by its words; "
    "nothing was written now). A line this turn shows is no longer true is "
    'retired with `Forget(id, "stale")`:'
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
        # A sub-agent's or hook's prompt is not the parent conversation's turn:
        # injecting parent memory leaks private context and poisons `shown`.
        if _is_nested(context):
            return HookResult()
        # A built-in hook runs on the chat's own loop, and the pass reads every
        # note in the store: on a thread, so the input box keeps taking keys.
        text = (
            await asyncio.to_thread(recall_text, context.prompt or "", cwd=context.cwd)
            if context.cwd
            else await asyncio.to_thread(recall_text, context.prompt or "")
        )
        if not text:
            return HookResult()
        return HookResult(modifications={"additionalContext": text})

    return recall


def _is_nested(context: "HookContext") -> bool:
    """Whether this prompt belongs to a sub-agent's or a hook's own run."""
    data = context.event_data
    return isinstance(data, dict) and bool(data.get("nested_run"))


def _raw_word_count(prompt: str) -> int:
    """Distinct raw word count of *prompt* before camelCase/compound splitting."""
    words = [word.lower() for word in _RAW_WORD_RE.findall(prompt)]
    longer = [word for word in words if len(word) >= _MIN_RAW_WORD_CHARS]
    return len(dict.fromkeys(longer or words))


def recall_text(prompt: str, *, cwd: str | None = None) -> str:
    """What the store says about *prompt*, or ``""`` when it says nothing.

    Empty is the normal answer: a prompt that names no subject in the store, a
    one-word prompt that hits no exact cue or id, and a claim this conversation
    has already been shown all read as nothing to add. Bodies stay off the
    per-prompt path so recall never tokenizes or scores evidence pages.
    """
    if not CFG.LLM_MEMORY_ENABLED:
        return ""
    prompt_terms = search.terms(prompt)
    if not prompt_terms:
        return ""
    short_prompt = _raw_word_count(prompt) < _MIN_TERMS
    active_scope = resolve_active_scope(cwd)
    shown = shown_claim_ids() | get_core_claims(cwd=cwd)
    hits = [
        hit
        for hit in search.search(
            prompt,
            limit=search.DEFAULT_LIMIT,
            include_body=False,
            active_scope=active_scope,
            skip=shown,
        )
        if (
            search.has_exact_cue_or_id_match(prompt, hit)
            if short_prompt
            else search.is_matching_subject(prompt, hit)
        )
    ][:RECALL_LIMIT]
    lines = _select_lines_within_budget(hits)
    if not lines:
        return ""
    # Recorded before the turn runs, so this session and the next both treat the
    # claim as given.
    note_claims_shown([hit.id for hit in hits[: len(lines)]])
    return "\n".join([RECALL_HEADER, search.RESULT_CONTRACT, *lines])


def _select_lines_within_budget(hits: "list[search.Hit]") -> list[str]:
    """*hits* as lines that fit the block's budget, whole lines only.

    A path cut in half cannot be opened, so the budget drops a line rather than
    truncating one.
    """
    lines: list[str] = []
    used = 0
    for hit in hits:
        line = _flag_missing_paths(hit).line()
        if used + len(line) > RECALL_MAX_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
    return lines


def _flag_missing_paths(hit: "search.Hit") -> "search.Hit":
    """*hit* with a note on the repo paths its claim names that no longer exist.

    A claim written before a restructure keeps naming the old layout, and the
    model trusts it; a bounded `stat` per path is cheaper than the wrong turn.
    The claim is flagged, not edited — the store is not touched.
    """
    note = describe_missing_claim_paths(hit.claim, is_read_allowed_now)
    return dataclasses.replace(hit, claim=hit.claim + note) if note else hit
