"""LLM notes and persistent memory store settings."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from zrb.config.env_field import EnvField, on_off
from zrb.config.mixins.hooks import parse_positive_int
from zrb.util.string.conversion import to_boolean


def _notes_dir_default(cfg) -> str:
    """`LLM_NOTES_DIR`: the configured value, else `~/.<root>/llm-notes`."""
    if cfg.DEFAULT_LLM_NOTES_DIR:
        return cfg.DEFAULT_LLM_NOTES_DIR
    return os.path.expanduser(os.path.join("~", f".{cfg.ROOT_GROUP_NAME}", "llm-notes"))


def _memory_dir_default(cfg) -> str:
    """`LLM_MEMORY_DIR`: the configured value, else the versioned store in the notes."""
    if cfg.DEFAULT_LLM_MEMORY_DIR:
        return cfg.DEFAULT_LLM_MEMORY_DIR
    return os.path.join(cfg.LLM_NOTES_DIR, "memory-v2")


class LLMMemoryMixin:
    if TYPE_CHECKING:
        ROOT_GROUP_NAME: str  # FoundationMixin

    def __init__(self) -> None:
        self.DEFAULT_LLM_NOTES_DIR: str = ""
        self.DEFAULT_LLM_MEMORY_ENABLED: str = "on"
        self.DEFAULT_LLM_MEMORY_DIR: str = ""
        self.DEFAULT_LLM_MEMORY_CORE_MAX_CHARS: str = "4000"
        self.DEFAULT_LLM_MEMORY_DIARY_MAX_CHARS: str = "40000"
        self.DEFAULT_LLM_MEMORY_DIARY_COMPACT_AT: str = "24000"
        self.DEFAULT_LLM_MEMORY_HANDOVER_MAX_CHARS: str = "700"
        self.DEFAULT_LLM_MEMORY_RECENT_MAX_CHARS: str = "1600"
        self.DEFAULT_LLM_MEMORY_RECENT_LOG_LINES: str = "4"
        self.DEFAULT_LLM_MEMORY_REVIEWER_ENABLED: str = "on"
        self.DEFAULT_LLM_MEMORY_REVIEWER_BATCH_TURNS: str = "3"
        self.DEFAULT_LLM_MEMORY_REVIEW_REPLAY_SECONDS: str = "60"
        self.DEFAULT_LLM_MEMORY_GIT_ENABLED: str = "on"
        self.DEFAULT_LLM_MEMORY_LOG_RETENTION_DAYS: str = "0"
        self.DEFAULT_LLM_MEMORY_RECEIPT_RETENTION_DAYS: str = "3"
        self.DEFAULT_LLM_MEMORY_LOCK_TIMEOUT: str = "30"
        self.DEFAULT_LLM_MEMORY_SCOPE: str = ""
        self.DEFAULT_LLM_MEMORY_WORKSPACE_ROOTS: str = ""
        self.DEFAULT_LLM_MEMORY_TOOL_GUARD_ENABLED: str = "on"
        super().__init__()

    LLM_MEMORY_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Master switch for the memory system. Off unregisters SearchMemory, "
            "Remember and Forget, suppresses the <memory> injection and the "
            "background reviewer, and leaves the store untouched on disk: a "
            "session with it off neither reads nor writes a memory. It is the "
            "privacy switch, not a choice between stores — the journal it "
            "replaced is gone."
        ),
    )

    LLM_NOTES_DIR = EnvField(
        str,
        default_factory=_notes_dir_default,
        doc=(
            "The notes directory: the memory store lives inside it as "
            "`memory-v2` (beside `memory-v1` for rollback), and it is what "
            "`zrb memory migrate` reads. One directory to back up. `.version` "
            "and `.version-v2` at its root record completed conversions."
        ),
    )

    LLM_MEMORY_DIR = EnvField(
        str,
        default_factory=_memory_dir_default,
        doc=(
            "The memory-v2 store: facts/, journal/{days,weeks,years,"
            "sessions}/, log/ and a git repository (the injected core is "
            "projected at runtime from facts/ rather than persisted to disk). "
            "It sits inside `LLM_NOTES_DIR` under a version segment so an "
            "older install keeps reading `memory-v1` safely and rollback is "
            "instant. Existing `memory-v1` stores are migrated losslessly on "
            "first use, once."
        ),
    )

    LLM_MEMORY_CORE_MAX_CHARS = EnvField(
        int,
        doc=(
            "Characters of the runtime-projected memory core — the pinned claims "
            "and open loops computed from `facts/` and injected on a "
            "conversation's first turn (never persisted to disk). The cap is "
            "enforced by refusal, not by truncation: a pin that does not fit "
            "fails and names the deficit, so the decision to forget happens in "
            "that turn. 0 means no pins fit."
        ),
    )

    LLM_MEMORY_DIARY_MAX_CHARS = EnvField(
        int,
        doc=(
            "Characters of one diary entry's body. A day grows as it goes on and "
            "`Remember(body_mode='a')` appends to it, so this is the length of a "
            "page rather than a budget for the conversation: a body is never "
            "injected, so raising it costs nothing until someone reads the day. A "
            "write is refused above it, and the refusal names the whole it would "
            "become."
        ),
    )

    LLM_MEMORY_DIARY_COMPACT_AT = EnvField(
        int,
        doc=(
            "Characters at which a diary page is compacted rather than grown: a "
            "paragraph that would carry the day past it is refused, and so is a "
            "rewrite that lands at or past it. Without a threshold the day only "
            "ever rewrites to its own ceiling, compacting every turn and freeing "
            "nothing, so the writer that arrives next is the one refused. Clamped "
            "to `LLM_MEMORY_DIARY_MAX_CHARS`: set at or above the cap it leaves "
            "only the cap."
        ),
    )

    LLM_MEMORY_HANDOVER_MAX_CHARS = EnvField(
        int,
        doc=(
            "Characters of a diary entry's handover: the state of play for the "
            "next session, replaced rather than appended. It is read back on a "
            "conversation's first turn, inside the `## Recent` cap, so this one is "
            "a context budget as well as a page."
        ),
    )

    LLM_MEMORY_RECENT_MAX_CHARS = EnvField(
        int,
        doc=(
            "Characters of the `## Recent` block injected beside the core: the "
            "newest handover, today's diary claim, and the last few log lines. "
            "Whole lines only — half a fact is worse than none."
        ),
    )

    LLM_MEMORY_RECENT_LOG_LINES = EnvField(
        int,
        doc=(
            "Log lines `## Recent` carries beside the handover and today's "
            "claim, today's first and yesterday's when today is short. 0 drops "
            "them: the block still carries the handover."
        ),
    )

    LLM_MEMORY_REVIEWER_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "The background reviewer that reads each completed turn and writes "
            "what is durable. Its normal answer is 'nothing', so it costs one "
            "small-model run per LLM_MEMORY_REVIEWER_BATCH_TURNS turns that "
            "recorded nothing. Off leaves "
            "writing entirely to the agent's own Remember calls."
        ),
    )

    LLM_MEMORY_REVIEWER_BATCH_TURNS = EnvField(
        parse_positive_int,
        doc=(
            "Completed turns the reviewer reads in one run. The reviewer's "
            "prompt, tool rounds and reasoning are a fixed cost per run, so "
            "reading three turns together pays it once. Turns wait on disk "
            "until this many are pending, and are also reviewed when the "
            "history is compacted, when the chat sits quiet "
            "(`LLM_IDLE_COMPACTION_DELAY_MINUTES`) and when the chat quits; a "
            "killed process leaves them queued for the next one. 1 reviews every "
            "turn on its own, as before."
        ),
    )

    LLM_MEMORY_REVIEW_REPLAY_SECONDS = EnvField(
        parse_positive_int,
        doc=(
            "Seconds an interactive chat spends, as it starts, reviewing the "
            "turns earlier conversations left queued, before its first prompt. "
            "What it cannot finish stays queued for the next start."
        ),
    )

    LLM_MEMORY_GIT_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Commit every memory write, so git is the audit log and the undo "
            "button. A commit failing never fails the write."
        ),
    )

    LLM_MEMORY_LOG_RETENTION_DAYS = EnvField(
        int,
        doc=(
            "Days of `log/` kept. 0 — the default — keeps every log day: the "
            "diary is never pruned, and neither is the log unless someone asks. "
            "A positive value deletes a day's log once it is older than that, "
            "which is the one destructive operation the memory has."
        ),
    )

    LLM_MEMORY_RECEIPT_RETENTION_DAYS = EnvField(
        int,
        doc=(
            "Days of `journal/sessions/` kept. 3 — the default — keeps the last "
            "three days of session receipts: a receipt is read by the reviewer "
            "that consolidates it, and the transcript it distilled stays in the "
            "history. 0 keeps every receipt. Only a `status: consolidated` "
            "receipt is deleted; one whose turns still wait for a review is "
            "never pruned, however old."
        ),
    )

    LLM_MEMORY_LOCK_TIMEOUT = EnvField(
        float,
        doc=(
            "Seconds a memory write waits for another writer before failing. "
            "The lock is taken before the file is read, so two writers on one "
            "subject cannot each read the old claim and drop each other's "
            "revision."
        ),
    )

    LLM_MEMORY_SCOPE = EnvField(
        str,
        doc=(
            "Explicit hierarchical memory scope for this session (for example "
            "`work/acme/payments` or `*` for global only). Empty auto-resolves "
            "from `.zrb-scope`, `LLM_MEMORY_WORKSPACE_ROOTS`, git remote, or "
            "directory name."
        ),
    )

    LLM_MEMORY_WORKSPACE_ROOTS = EnvField(
        str,
        doc=(
            "Comma-separated workspace root directories used to infer "
            "hierarchical memory scopes from relative paths (for example "
            "`~/workspace,~/work`)."
        ),
    )

    LLM_MEMORY_TOOL_GUARD_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "One-time PreToolUse soft-gate for mutating tools (`memory-cue-guard`). "
            "When on, a mutating call touching an unshown `closed_set` cue pauses "
            "once so the model sees the constraint before changing state, marks "
            "the claim shown, and lets an immediate retry proceed."
        ),
    )
