"""The memory reviewer: a Stop hook that writes what the turns taught.

The reviewer reads completed turns' transcripts and the memory tools, off the
critical path, so "nothing durable" is the normal outcome. It reads
`LLM_MEMORY_REVIEWER_BATCH_TURNS` turns per run (`memory_review_batch.py`); a
setting of 1 is one run per turn. It is handed the day too when the page is full,
because an append it cannot foresee is refused.

The log line is appended here rather than by the model: a hook on a conversation
event can describe the conversation and nothing else. An event log is exactly
what a hook can honestly write, while the *day* is not, which is why the diary
stays the reviewer's to author.

The reviewer is fire-and-forget. Nothing downstream sees whether it ran, so a run
that returns nothing is indistinguishable from a run that decided to record
nothing, and neither is an error.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_batch import (
    ReviewBatch,
    batch_timeout,
    create_review_flush_hook_config,
)
from zrb.llm.capabilities.hook.builtin.memory_reviewer_note import create_reviewer_note
from zrb.llm.capabilities.hook.builtin.registration import register_callable_hook
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import (
    AgentHookConfig,
    HookConfig,
    MatcherConfig,
)
from zrb.llm.capabilities.hook.contracts.types import (
    HookEvent,
    HookType,
    MatcherOperator,
)
from zrb.llm.capabilities.sandbox.policy import resolved_workspace_roots
from zrb.llm.capabilities.sandbox.state import get_effective_sandbox_policy
from zrb.llm.contracts.config.model_resolver import resolve_configured_small_model
from zrb.llm.contracts.memory import store
from zrb.llm.contracts.memory.model import injection_reason
from zrb.llm.contracts.memory.receipt import redact_secrets
from zrb.llm.contracts.memory.scope import resolve_active_scope
from zrb.llm.contracts.shared.input_source import INPUT_CHANNEL_KEY, is_user_request
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.contracts.util.live_context_block import split_live_context
from zrb.llm.contracts.util.spoken import split_spoken

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.capabilities.hook.contracts.interface import HookCallable
    from zrb.llm.capabilities.hook.manager import HookManager

_NAME = "memory-reviewer"

# The log-only hook a completed turn runs. It writes the day's event line and
# calls no model, so it is registered whenever memory is on — the reviewer's
# switch decides whether a turn is re-read, not whether it happened.
_COMPLETED_NAME = "memory-event-log"

# The log-only hook a cancelled turn runs. Separate from the reviewer because a
# cancelled turn is not a completed one: the reviewer's premise is a finished
# transcript, and what exists here is whatever streamed before the interrupt.
_INTERRUPT_NAME = "memory-interrupt-log"

# What a cancelled turn leaves in the log. It does not claim the turn had no
# reply: a queued job that is still finishing can be cancelled after its answer
# landed, so "cancelled" is true in both cases and "interrupted before a reply"
# would not be.
INTERRUPTED_LOG_TEXT = "the turn was cancelled"

# The log line's text, taken from the user prompt and the reply's first sentence.
# Long enough to recognise the turn, short enough that four lines still fit inside
# `## Recent` beside the week, handover and day lines.
_LOG_LINE_MAX_CHARS = 140
_USER_LOG_LINE_MAX_CHARS = 100

# What the log holds instead of a reply or user prompt whose text reads as an
# instruction. That text would be quoted back inside a later `<memory>` block, so
# the log is the one place where a turn's text can become a persistent payload;
# the event stays, the words do not.
WITHHELD_LOG_TEXT = "a reply was kept out of the log: its text reads as an instruction"
WITHHELD_USER_LOG_TEXT = (
    "a prompt was kept out of the log: its text reads as an instruction"
)

# A sensing plugin's nudge carries this explicit marker; unlike `[SYSTEM ...]`,
# it never collides with something a person would type.
_NUDGE_NOTE_RE = re.compile(r"\s*\[[^\]\n]*not typed by the user[^\]\n]*\]")

# A system-authored part merged alongside typed words in the same request
# (matches `finish_nudge_request._SYSTEM_NOTE_RE`). Used only to prefer a
# non-marker part when one sits beside it in the same request — never to
# discard a user's sole prompt.
_SYSTEM_NOTE_RE = re.compile(
    r"\s*(?:\[SYSTEM[\] ]|\[[^\]\n]*not typed by the user[^\]\n]*\])"
)
_HEADING_RE = re.compile(r"^#+\s")
_LIST_PREFIX_RE = re.compile(r"^(?:[>*]+|-)\s+")

# The batching reviewer each manager registered, for the session-start replay.
# Weak, so a manager that is gone takes its batch with it.
_review_batches: "WeakKeyDictionary[HookManager, ReviewBatch]" = WeakKeyDictionary()


def create_memory_reviewer_hook_config() -> HookConfig:
    """The reviewer's `HookConfig`, on the configured small model."""
    return HookConfig(
        name=_NAME,
        events=[HookEvent.STOP],
        type=HookType.AGENT,
        config=AgentHookConfig(
            system_prompt=get_prompt("memory_reviewer"),
            # `Read` is the fourth because the transcript is cut: a return arrives
            # as 600 characters at each end, and a claim about what a file holds
            # needs the file. Read re-derives it as the turn left it, which no
            # snapshot taken mid-turn can show.
            tools=["SearchMemory", "Remember", "Forget", "Read"],
            # Reviewing is distillation, and a model that did not write the turn
            # reads it with fewer of its blind spots.
            model=resolve_configured_small_model(),
            # The name a deployment sets `LLM_HOOK_MEMORY_REVIEWER_*` against.
            name=_NAME,
            # This hook runs off the critical path with no UI, so a `Remember`
            # that asks is a fact that is never recorded. The tool list above is
            # the whole surface approving reaches.
            auto_approve=True,
            # The workspace roots a turn of this process could touch (no package
            # caches and no mkdir side effects), resolved when the hook is built:
            # a check against the file the turn touched lands; a read of the rest
            # of the machine does not.
            read_paths=resolved_workspace_roots(get_effective_sandbox_policy()),
            input_note=create_reviewer_note,
        ),
        matchers=[
            MatcherConfig(
                # Every completed turn — computed in the runner because this is
                # a constant, and a matcher has no "always" operator.
                field="event_data.memory_due",
                operator=MatcherOperator.EQUALS,
                value=True,
            ),
            # A lane's Stop is not a turn to review: the flag the finish gate reads.
            MatcherConfig(
                field="event_data.nested_run",
                operator=MatcherOperator.EQUALS,
                value=False,
            ),
        ],
        is_async=True,
        # A one-shot `zrb llm chat` waits this long before cancelling, so it
        # does not kill the reviewer mid-round; the interactive quit caps it at
        # `HOOKS_EXIT_TIMEOUT`, and what it cuts stays queued. A deployment's
        # slower model raises it. A batch of several turns gets proportionally
        # more (a batch of one gets this).
        timeout=batch_timeout(CFG.LLM_HOOK_MEMORY_REVIEWER_TIMEOUT),
    )


def register_memory_reviewer_hook(manager: "HookManager") -> None:
    """Register the memory hooks the configuration asks for.

    Three hooks live here and only one calls a model. The two log hooks — a
    completed turn's event line and a cancelled turn's — are on whenever memory
    is, because the day's record is not the reviewer's business; the reviewer
    joins them when `LLM_MEMORY_REVIEWER_ENABLED` says so.

    When the reviewer reads more than one turn per run, its callable is swapped
    for `ReviewBatch.collect_turn`. A fourth hook, `memory-review-flush`,
    reviews the waiting turns at a compaction, an idle spell and the quit. With
    a batch of one the reviewer reads each turn as it always did, and the flush
    hook still drains a queue an earlier run with a larger batch left.
    """
    if not CFG.LLM_MEMORY_ENABLED:
        return
    register_callable_hook(
        manager, create_completed_log_hook_config(), create_completed_log_hook
    )
    register_callable_hook(
        manager, create_interrupt_log_hook_config(), create_interrupt_log_hook
    )
    if CFG.LLM_MEMORY_REVIEWER_ENABLED:
        if _NAME in manager.registry.get_configs():
            return
        config = create_memory_reviewer_hook_config()
        registered = manager.register_hook_config(config, source="builtin")
        if registered is None:
            return
        batch = ReviewBatch(registered)
        _review_batches[manager] = batch
        if CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS > 1:
            manager.remove_hook(registered)
            manager.add_hook(batch.collect_turn, config.events, config)
        # Installed whatever the batch size: a queue left on disk by a run with
        # a larger batch is drained by its conversation's next door, not
        # stranded because this run reviews each turn on its own.
        register_callable_hook(
            manager, create_review_flush_hook_config(), lambda: batch.flush_pending
        )


async def replay_memory_reviews(
    manager: "HookManager", on_start: "Callable[[int], None] | None" = None
) -> int:
    """Review the turns earlier conversations left queued; how many were read.

    The interactive session calls this before its first turn, so the memory
    block that turn reads already holds yesterday's claim, and a week note is
    not written from a week still missing a day. *manager* is the session's own:
    its reviewer is the one registered with this session's model and settings.
    A manager without a reviewer (memory or the reviewer off) has nothing to
    replay; a batch of one still replays what a larger batch left.
    """
    batch = _review_batches.get(manager)
    if batch is None:
        return 0
    context = HookContext(event=HookEvent.STOP, event_data={}, cwd=os.getcwd())
    return await batch.replay_pending(
        context, CFG.LLM_MEMORY_REVIEW_REPLAY_SECONDS, on_start
    )


def create_interrupt_log_hook_config() -> HookConfig:
    """The hook a cancelled turn runs: one event line, no model call.

    The `AgentHookConfig` is the shape `HookManager.add_hook` expects for a
    built-in; the callable registered beside it is what runs, and it never builds
    an agent. Nothing here may fail the teardown of a chat the user already quit.
    """
    return HookConfig(
        name=_INTERRUPT_NAME,
        events=[HookEvent.STOP],
        type=HookType.AGENT,
        config=_create_inert_agent_config(),
        matchers=[
            MatcherConfig(
                field="event_data.turn_cancelled",
                operator=MatcherOperator.EQUALS,
                value=True,
            )
        ],
        is_async=True,
        # No model is called, so this hook must not stretch the exit drain: the
        # manager extends it to a pending agent hook's own timeout. The write runs
        # in a thread and finishes even if the awaiting task is cancelled at the
        # ordinary budget.
        timeout=None,
    )


def create_completed_log_hook_config() -> HookConfig:
    """The hook a completed turn runs: one event line, no model call.

    Registered separately from the reviewer so the line survives
    `LLM_MEMORY_REVIEWER_ENABLED=off`: the event happened before any reviewer ran,
    and whether the turn is worth reviewing is not the same question as whether it
    happened at all.
    """
    return HookConfig(
        name=_COMPLETED_NAME,
        events=[HookEvent.STOP],
        type=HookType.AGENT,
        config=_create_inert_agent_config(),
        matchers=[
            MatcherConfig(
                field="event_data.memory_due",
                operator=MatcherOperator.EQUALS,
                value=True,
            )
        ],
        is_async=True,
        timeout=None,
    )


def create_completed_log_hook() -> "HookCallable":
    """Write the completed turn's event line and nothing else."""

    async def completed_log(context: "HookContext") -> "HookResult":
        # Off the loop: a lock wait or a slow git commit must not stall the turn
        # that just finished.
        await asyncio.to_thread(_append_event_line, context)
        return HookResult()

    return completed_log


def create_interrupt_log_hook() -> "HookCallable":
    """Write the interrupted turn's event line and nothing else."""

    async def interrupt_log(context: "HookContext") -> "HookResult":
        # Off the loop: a quit must not hold the event loop on the store's lock
        # polls or the git commit while it is torn down.
        await asyncio.to_thread(_write_log_line, context, INTERRUPTED_LOG_TEXT)
        return HookResult()

    return interrupt_log


def _create_inert_agent_config() -> AgentHookConfig:
    """The shape an agent hook needs to register, for a hook that builds no agent."""
    return AgentHookConfig(
        system_prompt=get_prompt("memory_reviewer"),
        tools=["SearchMemory", "Remember", "Forget"],
        model=resolve_configured_small_model(),
        auto_approve=True,
    )


def _append_event_line(context: "HookContext") -> None:
    """Append what the turn was, from the user's message and the reply's first sentence."""
    text = _format_event_text(
        _extract_user_message(context),
        context.last_assistant_message or "",
    )
    if not text:
        return
    _write_log_line(context, text)


def _format_event_text(user_message: str, assistant_message: str) -> str:
    """One sanitized event line from the turn's user prompt and assistant reply.

    Each side is checked against `injection_reason` on its own, so a withheld
    prompt does not erase a clean reply and vice versa. Secrets are redacted
    before truncation because `log/` is committed to git history.
    """
    user_part = _first_user_line(user_message)
    reply_part = _first_sentence(assistant_message)
    if user_part and injection_reason(user_part):
        user_part = WITHHELD_USER_LOG_TEXT
    if reply_part and injection_reason(reply_part):
        reply_part = WITHHELD_LOG_TEXT
    if user_part and reply_part:
        return f"User: {user_part} | Agent: {reply_part}"
    if user_part:
        return f"User: {user_part}"
    return reply_part


def _extract_user_message(context: "HookContext") -> str:
    """The user's message for this turn, with `<live-context>` removed.

    Uses `INPUT_CHANNEL_KEY` / `is_user_request` provenance rather than
    discarding user text by prefix: on `event_data["turn"]`, prefers the newest
    user-steered request, then falls back to the turn's opening non-unattended
    request so later unstamped retry/round-meter system requests never mask the
    user's ask while prompts beginning with `[SYSTEM` are preserved.
    """
    data = context.event_data if isinstance(context.event_data, dict) else {}
    turn = data.get("turn")
    if isinstance(turn, (list, tuple)) and turn:
        return _user_prompt_from_turn(turn)
    history = data.get("history")
    if isinstance(history, (list, tuple)) and history:
        return _user_prompt_from_history(history)
    if isinstance(context.prompt, str):
        return _strip_live_context_text(context.prompt)
    return ""


def _user_prompt_from_turn(messages: Sequence[object]) -> str:
    """The newest user-steered prompt in *messages*, else its opening user prompt."""
    for message in reversed(messages):
        if is_user_request(message):
            text = _user_prompt_in_message(message, allow_nudge=True)
            if text:
                return text
    for message in messages:
        if _is_unattended_request(message) or _is_tool_return_request(message):
            continue
        text = _user_prompt_in_message(message, allow_nudge=False)
        if text:
            return text
    return ""


def _user_prompt_from_history(messages: Sequence[object]) -> str:
    """The newest user prompt in a multi-turn *messages* history."""
    for message in reversed(messages):
        if _is_unattended_request(message):
            continue
        if is_user_request(message):
            text = _user_prompt_in_message(message, allow_nudge=True)
            if text:
                return text
            continue
        if _is_tool_return_request(message):
            continue
        text = _user_prompt_in_message(message, allow_nudge=False)
        if text:
            return text
    return ""


def _is_unattended_request(message: object) -> bool:
    """Whether *message* carries a non-user channel (background process / session)."""
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, Mapping):
        return False
    return INPUT_CHANNEL_KEY in metadata and not is_user_request(message)


def _is_tool_return_request(message: object) -> bool:
    """Whether an unstamped request carries tool returns (e.g. with a round-meter note)."""
    parts = getattr(message, "parts", None) or []
    return any(getattr(part, "part_kind", "") == "tool-return" for part in parts)


def _user_prompt_in_message(message: object, *, allow_nudge: bool) -> str:
    """Extract the user text from *message*'s `user-prompt` parts.

    When a request holds both a system/nudge part and a typed part (such as a
    sensing nudge merged beside the user's words), prefer the typed part. When
    the only `user-prompt` part starts with `[SYSTEM`, keep it — a user may
    type that prefix directly.
    """
    texts = [
        text
        for part in getattr(message, "parts", None) or []
        if getattr(part, "part_kind", "") == "user-prompt"
        and (text := _strip_live_context_text(getattr(part, "content", "")))
    ]
    if not texts:
        return ""
    typed = [text for text in texts if not _SYSTEM_NOTE_RE.match(text)]
    if typed:
        return typed[-1]
    if allow_nudge:
        return texts[0]
    non_nudge = [text for text in texts if not _NUDGE_NOTE_RE.match(text)]
    return non_nudge[0] if non_nudge else ""


def _strip_live_context_text(content: object) -> str:
    """Plain user text from a `user-prompt` part's *content*, without `<live-context>`."""
    if isinstance(content, str):
        return split_live_context(content)[0].strip()
    if isinstance(content, (list, tuple)):
        items = list(content)
        if items and isinstance(items[-1], str):
            message, live_context = split_live_context(items[-1])
            if live_context is not None:
                if message.strip():
                    items[-1] = message
                else:
                    items.pop()
        return " ".join(
            item.strip() for item in items if isinstance(item, str) and item.strip()
        )
    return ""


def _first_user_line(message: str) -> str:
    """The user message's first non-empty prose line, redacted and bounded.

    Code fences and markdown headings are skipped so a pasted block does not
    flood the day's log, while `#123`-style references stay intact.
    """
    in_fence = False
    for raw in message.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line or _HEADING_RE.match(line):
            continue
        cleaned = redact_secrets(" ".join(_LIST_PREFIX_RE.sub("", line).split()))
        if not cleaned:
            continue
        if len(cleaned) <= _USER_LOG_LINE_MAX_CHARS:
            return cleaned
        return cleaned[: _USER_LOG_LINE_MAX_CHARS - 1].rstrip() + "…"
    return ""


def _first_sentence(message: str) -> str:
    """The reply's first sentence, flattened to one line, redacted and bounded.

    A reply may open with a heading, a code fence or a list marker. Those are
    skipped rather than turned into a log line: an event log records what
    happened, and "## Outcome" says nothing happened.
    """
    in_fence = False
    for raw in message.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line or line.startswith("#"):
            continue
        line = _strip_speech_tags(line.lstrip(">-* ").strip())
        if not line:
            continue
        sentence = redact_secrets(line.split(". ")[0].rstrip("."))
        return sentence[: _LOG_LINE_MAX_CHARS - 1].strip() + (
            "…" if len(sentence) >= _LOG_LINE_MAX_CHARS else ""
        )
    return ""


def _strip_speech_tags(line: str) -> str:
    """*line* without the `<spoken>` markers: a log line is the event, not the tags.

    `split_spoken` decides which tags are markers (a tag inside an inline code
    span is a tag being quoted and stays); the log takes the shown copy.
    """
    _spoken, shown = split_spoken(line)
    return shown.strip()


def _write_log_line(context: "HookContext", text: str) -> None:
    """Put one event into the day's log, with the project it happened in.

    A turn that was cancelled has no reply to take a sentence from: its line is
    a fixed statement of the event, and it reaches the same file through the same
    lock and the same commit as `_append_event_line`.
    """
    if injection_reason(text):
        text = WITHHELD_LOG_TEXT
    try:
        with store.locked():
            store.append_log(
                text,
                tags=_format_log_tags(context),
                scope=resolve_active_scope(context.cwd),
            )
            store.prune_logs()
            # Inside the lock, like the memory tools' commits: `git_commit`
            # stages every managed path, so a commit outside it can sweep up a
            # writer's half-finished change or lose the race for `.git/index.lock`.
            # Best effort: a dropped commit is silent.
            store.git_commit(f"log: {store.today()}")
    except OSError:
        # The reply is already delivered; a log that could not be written is a
        # missing line, not a failed turn.
        return


def _format_log_tags(context: "HookContext") -> str:
    """`(zrb, <project>)` — where the work happened, for a human reading a day."""
    tags = ["zrb"]
    cwd = (context.cwd or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if cwd and cwd not in tags:
        tags.append(cwd)
    return ", ".join(tags)
