"""LLM content: history, snapshot, notes and memory dirs, self-review, summarization thresholds, file read limits."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from zrb.config.env_field import EnvField, on_off
from zrb.config.helper import (
    CONVERSATIONAL_TRIGGER_DEFAULT_CEILING,
    get_max_token_threshold,
    limit_token_threshold,
)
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
    return os.path.join(cfg.LLM_NOTES_DIR, "memory-v1")


class LLMContentMixin:
    if TYPE_CHECKING:
        # Attributes supplied by sibling mixins on the composed Config class.
        ENV_PREFIX: str  # FoundationMixin
        ROOT_GROUP_NAME: str  # FoundationMixin
        LLM_MAX_TOKEN_PER_MINUTE: int  # LLMLimitsMixin
        LLM_MAX_TOKEN_PER_REQUEST: int  # LLMLimitsMixin

    def __init__(self) -> None:
        self.DEFAULT_LLM_HISTORY_DIR: str = ""
        self.DEFAULT_LLM_USAGE_DIR: str = ""
        self.DEFAULT_LLM_HISTORY_BACKUP_RETAIN: str = "3"
        self.DEFAULT_LLM_PREVIOUS_MESSAGE_HISTORY_DIR: str = ""
        self.DEFAULT_LLM_PREVIOUS_MESSAGE_HISTORY_MAX_ENTRIES: str = "1000"
        self.DEFAULT_LLM_REWIND_ENABLED: str = "on"
        self.DEFAULT_LLM_SNAPSHOT_DIR: str = ""
        self.DEFAULT_LLM_SNAPSHOT_RETENTION: str = "30d"
        self.DEFAULT_LLM_SNAPSHOT_FILE_MAX_MB: str = "50"
        self.DEFAULT_LLM_SNAPSHOT_LOOSE_MAX_FILES: str = "5000"
        self.DEFAULT_LLM_SNAPSHOT_LOOSE_MAX_MB: str = "200"
        self.DEFAULT_LLM_SNAPSHOT_COMMAND_TIMEOUT: str = "30"
        self.DEFAULT_LLM_SNAPSHOT_OPERATION_TIMEOUT: str = "120"
        self.DEFAULT_LLM_SNAPSHOT_LOCK_TIMEOUT: str = "60"
        self.DEFAULT_LLM_HISTORY_RETENTION: str = "30d"
        self.DEFAULT_LLM_ARCHIVE_LOCK_TIMEOUT: str = "30"
        self.DEFAULT_LLM_AGENT_MESSAGE_LIMIT: str = "20"
        self.DEFAULT_LLM_SUBAGENT_HISTORY_RETAIN: str = "50"
        self.DEFAULT_LLM_AUTO_NAME_ENABLED: str = "on"
        self.DEFAULT_LLM_BATCH_TOOL_CALL_NUDGE_ENABLED: str = "on"
        self.DEFAULT_LLM_ROUND_METER_AFTER_REQUESTS: str = "20"
        self.DEFAULT_LLM_NOTES_DIR: str = ""
        self.DEFAULT_LLM_MEMORY_ENABLED: str = "on"
        self.DEFAULT_LLM_MEMORY_DIR: str = ""
        self.DEFAULT_LLM_MEMORY_CORE_MAX_CHARS: str = "4000"
        self.DEFAULT_LLM_MEMORY_DIARY_MAX_CHARS: str = "12000"
        self.DEFAULT_LLM_MEMORY_DIARY_COMPACT_AT: str = "10000"
        self.DEFAULT_LLM_MEMORY_HANDOVER_MAX_CHARS: str = "700"
        self.DEFAULT_LLM_MEMORY_RECENT_MAX_CHARS: str = "1600"
        self.DEFAULT_LLM_MEMORY_RECENT_LOG_LINES: str = "4"
        self.DEFAULT_LLM_MEMORY_REVIEWER_ENABLED: str = "on"
        self.DEFAULT_LLM_MEMORY_GIT_ENABLED: str = "on"
        self.DEFAULT_LLM_MEMORY_LOG_RETENTION_DAYS: str = "0"
        self.DEFAULT_LLM_MEMORY_LOCK_TIMEOUT: str = "30"
        self.DEFAULT_LLM_FINISH_NUDGE_ENABLED: str = "on"
        self.DEFAULT_LLM_FINISH_NUDGE_MODEL: str = ""
        self.DEFAULT_LLM_FINISH_NUDGE_FORK: str = "on"
        self.DEFAULT_LLM_FINISH_NUDGE_TIMEOUT: str = "45"
        self.DEFAULT_LLM_FINISH_NUDGE_MAX_TRACKED_TURNS: str = "64"
        self.DEFAULT_LLM_SHELL_JUDGE_ENABLED: str = "off"
        self.DEFAULT_LLM_SHELL_JUDGE_AUTO_APPROVE_ENABLED: str = "off"
        self.DEFAULT_LLM_HISTORY_SUMMARIZATION_WINDOW: str = "300"
        self.DEFAULT_LLM_HISTORY_TAIL_BUDGET_RATIO: str = "0.4"
        self.DEFAULT_LLM_HISTORY_TAIL_MAX_TOKENS: str = "12000"
        self.DEFAULT_LLM_SUMMARY_MAX_TOKEN_RATIO: str = "0.05"
        self.DEFAULT_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD: str = ""
        self.DEFAULT_LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD: str = ""
        self.DEFAULT_LLM_REPO_ANALYSIS_EXTRACTION_TOKEN_THRESHOLD: str = ""
        self.DEFAULT_LLM_REPO_ANALYSIS_SUMMARIZATION_TOKEN_THRESHOLD: str = ""
        self.DEFAULT_LLM_FILE_ANALYSIS_TOKEN_THRESHOLD: str = ""
        self.DEFAULT_LLM_HISTORY_MAX_DISPLAY_CHARS: str = "5000"
        self.DEFAULT_LLM_HISTORY_TRUNCATE_LENGTH: str = "100"
        super().__init__()

    LLM_HISTORY_DIR = EnvField(
        str,
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_HISTORY_DIR
            if cfg.DEFAULT_LLM_HISTORY_DIR
            else os.path.expanduser(
                os.path.join("~", f".{cfg.ROOT_GROUP_NAME}", "llm-history")
            )
        ),
        doc="Directory for LLM conversation history files.",
    )

    LLM_USAGE_DIR = EnvField(
        str,
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_USAGE_DIR
            if cfg.DEFAULT_LLM_USAGE_DIR
            else os.path.expanduser(
                os.path.join("~", f".{cfg.ROOT_GROUP_NAME}", "llm-usage")
            )
        ),
        doc=(
            "Directory for the local LLM usage logs: `usage-YYYY-MM.jsonl` holds "
            "one JSON line per completed run (token counts, request and "
            "tool-call counts, per-tool call and error counts by tool name, the "
            "run's duration and its cost when the model is priced). Numbers and "
            "tool names only — no prompt text, tool arguments, file paths or file "
            "content — which is what lets `/usage` work without an opt-in."
        ),
    )

    LLM_PREVIOUS_MESSAGE_HISTORY_DIR = EnvField(
        str,
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_PREVIOUS_MESSAGE_HISTORY_DIR
            if cfg.DEFAULT_LLM_PREVIOUS_MESSAGE_HISTORY_DIR
            else os.path.expanduser(
                os.path.join(
                    "~", f".{cfg.ROOT_GROUP_NAME}", "llm-previous-message-history"
                )
            )
        ),
        doc=(
            "Directory for the cross-session previous-message history the chat "
            "input box recalls with Up/Down. Holds one file of the user "
            "messages submitted across every session."
        ),
    )

    LLM_PREVIOUS_MESSAGE_HISTORY_MAX_ENTRIES = EnvField(
        int,
        fallback=0,
        doc=(
            "Maximum previous user messages kept in the cross-session input "
            "history. Older entries are dropped first. 0 keeps every entry."
        ),
    )

    LLM_SNAPSHOT_DIR = EnvField(
        str,
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_SNAPSHOT_DIR
            if cfg.DEFAULT_LLM_SNAPSHOT_DIR
            else os.path.expanduser(
                os.path.join("~", f".{cfg.ROOT_GROUP_NAME}", "llm-snapshots")
            )
        ),
        doc="Directory for LLM conversation snapshots.",
    )

    LLM_SNAPSHOT_RETENTION = EnvField(
        str,
        doc=(
            "How long a conversation's rewind history is kept after its newest "
            "snapshot (e.g. 30d, 2w); older histories are dropped, and their "
            "files pruned from the snapshot store, when a later session starts "
            "in the same directory. 0 keeps every history."
        ),
    )

    LLM_AUTO_NAME_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Rename a conversation that still has its generated name, after "
            "its first message, to `<generated-name>-<topic>` using the small "
            "model. A name you chose is never renamed."
        ),
    )

    LLM_AUTO_NAME_MODEL = EnvField(
        str,
        doc=(
            "Model that names a conversation. Empty uses the small model "
            "({ENV_PREFIX}_LLM_SMALL_MODEL, else the main model)."
        ),
    )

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
            "`memory-v1`, and it is what `zrb memory migrate` reads. One "
            "directory to back up, and the notes the store was converted from "
            "stay beside it. `.version` at its root records that the conversion "
            "ran."
        ),
    )

    LLM_MEMORY_DIR = EnvField(
        str,
        default_factory=_memory_dir_default,
        doc=(
            "The memory store: core.md, facts/, diary/, log/ and a git "
            "repository. It sits inside `LLM_NOTES_DIR` under a version segment "
            "because two zrb installs share this machine, and an older install "
            "must not read a newer format as its own. Unconverted notes in the "
            "notes directory are read into the store on first use, once."
        ),
    )

    LLM_MEMORY_CORE_MAX_CHARS = EnvField(
        int,
        doc=(
            "Characters of `core.md` — the pinned claims and open loops injected "
            "on a conversation's first turn. The cap is enforced by refusal, not "
            "by truncation: a pin that does not fit fails and names the deficit, "
            "so the decision to forget happens in that turn. 0 means no pins fit "
            "and the core is never written."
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
            "small-model call on a turn that recorded nothing. Off leaves "
            "writing entirely to the agent's own Remember calls."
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

    LLM_MEMORY_LOCK_TIMEOUT = EnvField(
        float,
        doc=(
            "Seconds a memory write waits for another writer before failing. "
            "The lock is taken before the file is read, so two writers on one "
            "subject cannot each read the old claim and drop each other's "
            "revision."
        ),
    )

    LLM_FINISH_NUDGE_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Master switch for the built-in finish-nudge Stop hook. A turn is "
            "nudged once when a judge agent with a fresh context reads what was "
            "asked, the answer given, and the tool calls the turn made, and "
            "finds the job unfinished. It reads no phrases, so the language the "
            "turn was written in does not change what it catches. On by default, "
            "because a turn that announces the work instead of doing it is the "
            "failure the prompt alone has been observed not to prevent. Costs "
            "one judge run per turn."
        ),
    )

    LLM_FINISH_NUDGE_MODEL = EnvField(
        str,
        doc=(
            "Model for the finish-nudge judge. Empty uses the run's own model; a "
            "different model shares fewer of the author's blind spots."
        ),
    )

    LLM_FINISH_NUDGE_FORK = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Let the finish-nudge judge continue the turn's last request instead "
            "of reading a digest of it: the provider reads the conversation from "
            "its cache, and the judge sees every tool result whole. Applies only "
            "when the judge runs on the turn's own model. Off gives the judge a "
            "fresh context and a digest, as before."
        ),
    )

    LLM_FINISH_NUDGE_TIMEOUT = EnvField(
        int,
        doc=(
            "Seconds the finish-nudge judge may take. When it runs out the judge "
            "is cancelled — its model request included — and the turn ends "
            "unjudged rather than waiting."
        ),
    )

    LLM_FINISH_NUDGE_MAX_TRACKED_TURNS = EnvField(
        int,
        doc=(
            "Turns whose nudge the finish-nudge gate remembers at once. A turn "
            "that ends mid-continuation (cancelled, capped) never clears its "
            "entry, so the oldest past this many are dropped; a dropped turn that "
            "does come back can be nudged again."
        ),
    )

    LLM_SHELL_JUDGE_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "A small-model judge consulted on every shell command that reaches "
            "an approval prompt — the last stop before a person is asked, and "
            "below every rule, since a rule someone wrote outranks an opinion. "
            "It costs one small-model call per judged command and cannot widen "
            "anything on its own: it adds one line to the prompt saying what it "
            "saw. Off by default. Not a security boundary — the sandbox is."
        ),
    )

    LLM_SHELL_JUDGE_AUTO_APPROVE_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Let the shell judge skip the prompt when its verdict is `safe`. "
            "Only `safe` — caution, dangerous and a judge that failed all still "
            "ask — and never over a permission `ask`, a hook's `ask`, or a call "
            "that wants the sandbox off. Meaningless without "
            "LLM_SHELL_JUDGE_ENABLED. Off by default: this is the knob that "
            "trades a prompt for the judge's false negatives (~17% of real "
            "overeager actions, by Anthropic's own measurement)."
        ),
    )

    LLM_REWIND_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Snapshot the working directory before each turn so /rewind can "
            "restore it: every repository under it by its own .gitignore, and "
            "the files outside any repository up to LLM_SNAPSHOT_LOOSE_MAX_FILES "
            "/ LLM_SNAPSHOT_LOOSE_MAX_MB — past that, rewind is off for the "
            "session and says why. A file larger than LLM_SNAPSHOT_FILE_MAX_MB "
            "is left out, as if ignored: rewind neither restores nor removes it."
        ),
    )

    LLM_AGENT_MESSAGE_LIMIT = EnvField(
        int,
        fallback=20,
        doc=(
            "Maximum messages the main agent and one delegated sub-agent may "
            "send each other (both directions together) before the send "
            "tools refuse, so two agents cannot answer each other forever. "
            "Human messages do not count."
        ),
    )

    LLM_SUBAGENT_HISTORY_RETAIN = EnvField(
        int,
        fallback=50,
        doc=(
            "Maximum number of persisted delegated sub-agent sessions to keep "
            "on disk across all agent types; the oldest are pruned on each "
            "new one. Unlike ordinary conversations, each delegation writes a "
            "session under a brand-new, never-reused name, so nothing else "
            "bounds this — leaving it uncapped fills the disk over a "
            "long-running or heavily-delegating session. -1 keeps every one "
            "(only if you are certain you want that)."
        ),
    )

    LLM_SNAPSHOT_FILE_MAX_MB = EnvField(
        float,
        doc=(
            "A file larger than this many MB is left out of every snapshot — "
            "rewind's and the self-review gate's — as if ignored: rewind "
            "neither restores nor removes it, and self-review does not diff it."
        ),
    )

    LLM_SNAPSHOT_LOOSE_MAX_FILES = EnvField(
        int,
        doc=(
            "Most files a snapshot takes outside every git repository, where no "
            "ignore rule bounds it. Past it, rewind is off for the session and "
            "self-review falls back to the file tools' paths."
        ),
    )

    LLM_SNAPSHOT_LOOSE_MAX_MB = EnvField(
        float,
        doc=(
            "Most MB a snapshot takes outside every git repository; past it, the "
            "same as LLM_SNAPSHOT_LOOSE_MAX_FILES."
        ),
    )

    LLM_SNAPSHOT_COMMAND_TIMEOUT = EnvField(
        float,
        doc=(
            "Seconds one git command of a snapshot may take before it is killed. "
            "A rewind snapshot that runs out turns rewind off for the session."
        ),
    )

    LLM_SNAPSHOT_OPERATION_TIMEOUT = EnvField(
        float,
        doc=(
            "Seconds one rewind snapshot or restore may take as a whole, every "
            "git command in it included, once it holds the store; running out "
            "turns rewind off for the session."
        ),
    )

    LLM_SNAPSHOT_LOCK_TIMEOUT = EnvField(
        float,
        doc=(
            "Seconds a rewind snapshot or restore waits for another session's "
            "operation on the same directory before that one operation fails. "
            "Not counted against LLM_SNAPSHOT_OPERATION_TIMEOUT."
        ),
    )

    LLM_HISTORY_RETENTION = EnvField(
        str,
        doc=(
            "How long an auto-named conversation's history is kept after its "
            "last save (e.g. 30d, 2w), with its backups. A conversation you "
            "named — with /save, or a session name of your own — is kept "
            "forever; an auto-generated name (like bold-arch-1234) is what "
            "marks one as disposable. Pruned on the first save of each "
            "session. 0 keeps every history."
        ),
    )

    LLM_ARCHIVE_LOCK_TIMEOUT = EnvField(
        float,
        doc=(
            "Seconds a verbatim archive append waits for another writer before "
            "returning no archive pointer. Zero or negative fails immediately."
        ),
    )

    LLM_HISTORY_BACKUP_RETAIN = EnvField(
        int,
        fallback=0,
        doc=(
            "Number of timestamped history backups to keep per conversation. "
            "0 disables backup writes entirely. -1 keeps every backup."
        ),
    )

    LLM_BATCH_TOOL_CALL_NUDGE_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Remind the model, once, when three consecutive rounds each carried "
            "a single Read, Grep, Glob or LS call on different arguments. Every "
            "round re-sends the whole conversation, so a lookup issued alone "
            "pays for the context again; the reminder names the pattern and "
            "nothing else, and is not repeated while one is still in the "
            "history. Never counted for Shell, Write or Edit, whose next call "
            "usually needs the previous output, and never sent to a model known "
            "to malform parallel calls. Default: on."
        ),
    )

    LLM_ROUND_METER_AFTER_REQUESTS = EnvField(
        int,
        doc=(
            "How many requests a turn may make before each further request "
            "carries the round-cost note: the request's number in the turn, the "
            "tokens it re-sends, and that calls which do not depend on each "
            "other belong in one response. The note is appended to the outbound "
            "request and never written to the history. 0 disables it. Never "
            "sent to a model known to malform parallel calls. Default: 20."
        ),
    )

    LLM_HISTORY_SUMMARIZATION_WINDOW = EnvField(
        int,
        fallback=0,
        doc=(
            "Most messages kept verbatim after summarization. A backstop for "
            "histories of many small messages: token pressure is what normally "
            "triggers summarization and bounds the kept tail."
        ),
    )

    LLM_HISTORY_TAIL_BUDGET_RATIO = EnvField(
        float,
        fallback=0.4,
        doc=(
            "Share of the summarization threshold the verbatim tail may fill: "
            "the newest messages that fit it are kept word for word instead of "
            "being summarized, so the rest of the window remains for the "
            "conversation that follows. 0.4 is 150,000 tokens on a 500,000-token "
            "window. The ratio is a budget and not a target: the split usually "
            "keeps less, because it prefers a turn boundary and the message "
            "window caps the count. Values outside 0.05-0.8 are clamped, since 0 "
            "would keep no recent conversation at all and a tail filling the "
            "threshold would make a compaction free nothing. See "
            "LLM_HISTORY_TAIL_MAX_TOKENS for the absolute ceiling that applies "
            "whichever of the two is smaller."
        ),
    )

    LLM_HISTORY_TAIL_MAX_TOKENS = EnvField(
        int,
        fallback=12_000,
        doc=(
            "Absolute ceiling on the verbatim tail, in tokens, applied on top of "
            "LLM_HISTORY_TAIL_BUDGET_RATIO: whichever is smaller wins. A share of "
            "a large window is still a lot of transcript — on a 500,000-token "
            "window the 0.4 ratio alone allows 150,000 tokens, roughly twenty "
            "times the room a summary gets for saying what the work was — and the "
            "next turn re-reads every one of them. The tail is a handover, not "
            "evidence: the messages it replaces are archived in full. 0 disables "
            "the ceiling and leaves the ratio in charge."
        ),
    )

    LLM_SUMMARY_MAX_TOKEN_RATIO = EnvField(
        float,
        fallback=0.0,
        doc=(
            "Share of the summarization threshold one summary may fill, so the "
            "bound scales with the model's window instead of fixing a token "
            "count: 0.05 is 18,750 tokens on a 500,000-token window and the "
            "floor below that. A summary over the cap is shortened before it "
            "replaces the history; 0 disables the cap."
        ),
    )

    LLM_HISTORY_MAX_DISPLAY_CHARS = EnvField(
        int,
        fallback=0,
        doc="Maximum characters to display in history.",
    )

    LLM_HISTORY_TRUNCATE_LENGTH = EnvField(
        int,
        fallback=0,
        doc="Character length for history truncation.",
    )

    LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD = EnvField(
        int,
        transform=lambda v, cfg: limit_token_threshold(
            v, 0.75, cfg.LLM_MAX_TOKEN_PER_MINUTE, cfg.LLM_MAX_TOKEN_PER_REQUEST
        ),
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD
            or str(
                min(
                    CONVERSATIONAL_TRIGGER_DEFAULT_CEILING,
                    get_max_token_threshold(
                        0.75,
                        cfg.LLM_MAX_TOKEN_PER_MINUTE,
                        cfg.LLM_MAX_TOKEN_PER_REQUEST,
                    ),
                )
            )
        ),
        doc=(
            "Token threshold for conversational summarization. Unset, it is 75% "
            "of the model's prompt budget, capped at "
            f"{CONVERSATIONAL_TRIGGER_DEFAULT_CEILING} tokens. Set explicitly, it "
            "is a fixed value instead, clamped only to that 75% budget."
        ),
    )

    LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD = EnvField(
        int,
        transform=lambda v, cfg: limit_token_threshold(
            v, 0.6, cfg.LLM_MAX_TOKEN_PER_MINUTE, cfg.LLM_MAX_TOKEN_PER_REQUEST
        ),
        # A tool result keeps a token-budgeted head and tail and is replaced by
        # a pointer to its verbatim text, so this is a *pruning* budget, not a
        # point at which a model rewrites the output.
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD or "8000"
        ),
        doc=(
            "Token budget for one tool result before it is pruned to a head, a "
            "tail and a pointer to the verbatim file. The effective budget is "
            "at least 64 tokens, and at least the measured size of the marker "
            "and the pointer: a path is never truncated to fit."
        ),
    )

    LLM_REPO_ANALYSIS_EXTRACTION_TOKEN_THRESHOLD = EnvField(
        int,
        transform=lambda v, cfg: limit_token_threshold(
            v, 0.4, cfg.LLM_MAX_TOKEN_PER_MINUTE, cfg.LLM_MAX_TOKEN_PER_REQUEST
        ),
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_REPO_ANALYSIS_EXTRACTION_TOKEN_THRESHOLD
            or str(
                get_max_token_threshold(
                    0.4,
                    cfg.LLM_MAX_TOKEN_PER_MINUTE,
                    cfg.LLM_MAX_TOKEN_PER_REQUEST,
                )
            )
        ),
        doc="Token threshold for repo analysis extraction.",
    )

    LLM_REPO_ANALYSIS_SUMMARIZATION_TOKEN_THRESHOLD = EnvField(
        int,
        transform=lambda v, cfg: limit_token_threshold(
            v, 0.4, cfg.LLM_MAX_TOKEN_PER_MINUTE, cfg.LLM_MAX_TOKEN_PER_REQUEST
        ),
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_REPO_ANALYSIS_SUMMARIZATION_TOKEN_THRESHOLD
            or str(
                get_max_token_threshold(
                    0.4,
                    cfg.LLM_MAX_TOKEN_PER_MINUTE,
                    cfg.LLM_MAX_TOKEN_PER_REQUEST,
                )
            )
        ),
        doc="Token threshold for repo analysis summarization.",
    )

    LLM_FILE_ANALYSIS_TOKEN_THRESHOLD = EnvField(
        int,
        transform=lambda v, cfg: limit_token_threshold(
            v, 0.4, cfg.LLM_MAX_TOKEN_PER_MINUTE, cfg.LLM_MAX_TOKEN_PER_REQUEST
        ),
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_FILE_ANALYSIS_TOKEN_THRESHOLD
            or str(
                get_max_token_threshold(
                    0.4,
                    cfg.LLM_MAX_TOKEN_PER_MINUTE,
                    cfg.LLM_MAX_TOKEN_PER_REQUEST,
                )
            )
        ),
        doc="Token threshold for file analysis.",
    )
