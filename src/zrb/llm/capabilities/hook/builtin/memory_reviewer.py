"""The memory reviewer: a Stop hook that writes what the turn taught.

The reviewer reads one completed turn's transcript and the three memory tools,
off the critical path, so "nothing durable" is the normal outcome. It is handed
the day too when the page is full, because an append it cannot foresee is
refused.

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
from datetime import datetime
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_reviewer_note import create_reviewer_note
from zrb.llm.capabilities.hook.builtin.registration import register_callable_hook
from zrb.llm.capabilities.hook.contracts.interface import HookResult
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
from zrb.llm.capabilities.sandbox.policy import resolved_writable_roots
from zrb.llm.capabilities.sandbox.state import get_effective_sandbox_policy
from zrb.llm.contracts.config.model_resolver import resolve_configured_small_model
from zrb.llm.contracts.memory import store, surface
from zrb.llm.contracts.memory.model import injection_reason
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.contracts.util.spoken import split_spoken

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookContext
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

# The log line's text, taken from the reply's first sentence. Long enough to
# recognise the turn, short enough that twenty of them fit one day file.
_LOG_LINE_MAX_CHARS = 140

# What the log holds instead of a reply whose text reads as an instruction. That
# text would be quoted back inside a later `<memory>` block, so the log is the one
# place where the assistant's own output can become a persistent payload; the
# event stays, the words do not.
WITHHELD_LOG_TEXT = "a reply was kept out of the log: its text reads as an instruction"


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
            # The roots a turn of this process could write, resolved when the hook
            # is built: a check against the file the turn touched lands; a read
            # of the rest of the machine does not.
            read_paths=resolved_writable_roots(get_effective_sandbox_policy()),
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
        # Shutdown waits this long before cancelling, so a one-shot `zrb llm
        # chat` does not kill the reviewer mid-round. A deployment's slower
        # model raises it, and quitting waits that much longer.
        timeout=CFG.LLM_HOOK_MEMORY_REVIEWER_TIMEOUT,
    )


def register_memory_reviewer_hook(manager: "HookManager") -> None:
    """Register the memory hooks the configuration asks for.

    Three hooks live here and only one calls a model. The two log hooks — a
    completed turn's event line and a cancelled turn's — are on whenever memory
    is, because the day's record is not the reviewer's business; the reviewer
    joins them when `LLM_MEMORY_REVIEWER_ENABLED` says so.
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
        manager.register_hook_config(
            create_memory_reviewer_hook_config(), source="builtin"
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
        await asyncio.to_thread(_record_turn_surface, context)
        await asyncio.to_thread(_append_event_line, context)
        return HookResult()

    return completed_log


def create_interrupt_log_hook() -> "HookCallable":
    """Write the interrupted turn's event line and nothing else."""

    async def interrupt_log(context: "HookContext") -> "HookResult":
        # Off the loop: a quit must not hold the event loop on the store's lock
        # polls or the git commit while it is torn down.
        # A cancelled turn still ends what its recall surfaced: without the
        # boundary, a later reply naming the claim is credited to this surface.
        await asyncio.to_thread(_record_turn_surface, context)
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


def _record_turn_surface(context: "HookContext") -> None:
    """Mark the surfaced claims this turn's reply named back.

    Deterministic and free: the ledger knows what this conversation was shown,
    and a reply that names a claim has read it. A claim that steers a turn
    without being named still counts as uncited, which is the floor `surface`
    states rather than hides.

    Stamped with the turn's end, which the Stop payload took before this
    background hook was spawned: the next prompt's recall may write first, and
    the ledger is read by time. A sub-agent's Stop is skipped: it shares the
    conversation key, and its reply is not the parent's, so ending the parent's
    surface there would leave the parent's own reply nothing to cite.
    """
    data = context.event_data if isinstance(context.event_data, dict) else {}
    if data.get("nested_run"):
        return
    surface.record_cited(context.last_assistant_message or "", at=_turn_ended_at(data))


def _turn_ended_at(data: dict) -> "datetime | None":
    """The Stop payload's end of turn, or ``None`` when it has none (a cancel)."""
    raw = data.get("turn_ended_at")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _append_event_line(context: "HookContext") -> None:
    """Append what the turn was, taken from the reply's own first sentence."""
    text = _first_sentence(context.last_assistant_message or "")
    if not text:
        return
    _write_log_line(context, text)


def _first_sentence(message: str) -> str:
    """The reply's first sentence, flattened to one line and bounded.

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
        sentence = line.split(". ")[0].rstrip(".")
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
            store.append_log(text, tags=_format_log_tags(context))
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
