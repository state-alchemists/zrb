"""LLM conversation history, usage logs, auto-naming, and review-gate settings."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from zrb.config.env_field import EnvField, on_off
from zrb.util.string.conversion import to_boolean


class LLMHistoryMixin:
    if TYPE_CHECKING:
        ENV_PREFIX: str  # FoundationMixin
        ROOT_GROUP_NAME: str  # FoundationMixin

    def __init__(self) -> None:
        self.DEFAULT_LLM_HISTORY_DIR: str = ""
        self.DEFAULT_LLM_USAGE_DIR: str = ""
        self.DEFAULT_LLM_TRACE_ENABLED: str = "off"
        self.DEFAULT_LLM_SESSION_MESSAGE_DIR: str = ""
        self.DEFAULT_LLM_HISTORY_BACKUP_RETAIN: str = "3"
        self.DEFAULT_LLM_PREVIOUS_MESSAGE_HISTORY_DIR: str = ""
        self.DEFAULT_LLM_PREVIOUS_MESSAGE_HISTORY_MAX_ENTRIES: str = "1000"
        self.DEFAULT_LLM_HISTORY_RETENTION: str = "30d"
        self.DEFAULT_LLM_ARCHIVE_LOCK_TIMEOUT: str = "30"
        self.DEFAULT_LLM_AGENT_MESSAGE_LIMIT: str = "20"
        self.DEFAULT_LLM_SUBAGENT_HISTORY_RETAIN: str = "50"
        self.DEFAULT_LLM_AUTO_NAME_ENABLED: str = "on"
        self.DEFAULT_LLM_BATCH_TOOL_CALL_NUDGE_ENABLED: str = "on"
        self.DEFAULT_LLM_ROUND_METER_AFTER_REQUESTS: str = "20"
        self.DEFAULT_LLM_FINISH_NUDGE_ENABLED: str = "on"
        self.DEFAULT_LLM_FINISH_NUDGE_TIMEOUT: str = "45"
        self.DEFAULT_LLM_FINISH_NUDGE_MAX_TRACKED_TURNS: str = "64"
        self.DEFAULT_LLM_SHELL_JUDGE_ENABLED: str = "off"
        self.DEFAULT_LLM_SHELL_JUDGE_AUTO_APPROVE_ENABLED: str = "off"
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

    LLM_SESSION_MESSAGE_DIR = EnvField(
        str,
        default_factory=lambda cfg: (
            cfg.DEFAULT_LLM_SESSION_MESSAGE_DIR
            if cfg.DEFAULT_LLM_SESSION_MESSAGE_DIR
            else os.path.expanduser(
                os.path.join("~", f".{cfg.ROOT_GROUP_NAME}", "llm-session-message")
            )
        ),
        doc=(
            "Directory where chat sessions leave messages for each other: one "
            "inbox folder per conversation and one presence record per running "
            "session. Every session that should reach another must share it."
        ),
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

    LLM_TRACE_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Write a turn trace: `trace-YYYY-MM.jsonl` beside the usage log in "
            "`{ENV_PREFIX}_LLM_USAGE_DIR`, one JSON line per notable stage of a "
            "turn (the model resolved, each hook that ran, each retry that "
            "rewrote the history, each tool result pruned, each compaction, "
            "each round of requests). Stage names, counts and durations only — "
            "no prompt text. Off by default; when off nothing is written and "
            "nothing is measured."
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
