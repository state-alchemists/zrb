"""LLM history summarization and analysis token-threshold settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.config.env_field import EnvField
from zrb.config.helper import (
    CONVERSATIONAL_TRIGGER_DEFAULT_CEILING,
    get_max_token_threshold,
    limit_token_threshold,
)


class LLMSummarizationMixin:
    if TYPE_CHECKING:
        LLM_MAX_TOKEN_PER_MINUTE: int  # LLMLimitsMixin
        LLM_MAX_TOKEN_PER_REQUEST: int  # LLMLimitsMixin

    def __init__(self) -> None:
        self.DEFAULT_LLM_HISTORY_SUMMARIZATION_WINDOW: str = "300"
        self.DEFAULT_LLM_HISTORY_TAIL_BUDGET_RATIO: str = "0.4"
        self.DEFAULT_LLM_HISTORY_TAIL_MAX_TOKENS: str = "12000"
        self.DEFAULT_LLM_SUMMARY_MAX_TOKEN_RATIO: str = "0.05"
        self.DEFAULT_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD: str = ""
        self.DEFAULT_LLM_IDLE_COMPACTION_DELAY_MINUTES: str = "15"
        self.DEFAULT_LLM_IDLE_COMPACTION_THRESHOLD_RATIO: str = "0.7"
        self.DEFAULT_LLM_COLD_CACHE_MASK_MINUTES: str = "20"
        self.DEFAULT_LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD: str = ""
        self.DEFAULT_LLM_REPO_ANALYSIS_EXTRACTION_TOKEN_THRESHOLD: str = ""
        self.DEFAULT_LLM_REPO_ANALYSIS_SUMMARIZATION_TOKEN_THRESHOLD: str = ""
        self.DEFAULT_LLM_FILE_ANALYSIS_TOKEN_THRESHOLD: str = ""
        super().__init__()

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

    LLM_IDLE_COMPACTION_DELAY_MINUTES = EnvField(
        float,
        fallback=15.0,
        doc=(
            "Minutes a chat must sit quiet after a turn before its history is "
            "compacted while nobody is waiting, when it is large enough to be "
            "near the trigger (LLM_IDLE_COMPACTION_THRESHOLD_RATIO). A provider's "
            "prefix cache lapses after a quiet spell -- about 20 minutes on the "
            "providers measured -- and the summary has to be written before it "
            "does: then it reads the conversation at cache price, and the next "
            "turn opens on the compacted history instead of re-reading the whole "
            "one cold. Fires once per quiet spell; a message typed meanwhile "
            "waits behind it and Esc cancels it. 0 turns it off."
        ),
    )

    LLM_IDLE_COMPACTION_THRESHOLD_RATIO = EnvField(
        float,
        fallback=0.7,
        doc=(
            "Share of the conversational summarization threshold a quiet "
            "history must reach before LLM_IDLE_COMPACTION_DELAY_MINUTES "
            "compacts it. Below it the history is left alone: a compaction "
            "costs a summary and the detail it drops, and only a history close "
            "to the trigger was going to pay that soon anyway. 0 compacts on "
            "every quiet spell; 1 only a history the next turn would compact "
            "regardless. Values outside 0-1 are clamped."
        ),
    )

    LLM_COLD_CACHE_MASK_MINUTES = EnvField(
        float,
        fallback=20.0,
        doc=(
            "Minutes since the previous model response after which a turn "
            "treats the provider's prefix cache as lapsed -- about 20 minutes "
            "on the providers measured. The history is then re-read at full "
            "price whatever it holds, so the tool results older than the most "
            "recent 20 messages are replaced with a pointer to their verbatim "
            "file before the request is sent, and the model can open the file "
            "if it needs one. Applied at the start of a turn, after "
            "compaction, and never to the recent messages. 0 turns it off."
        ),
    )

    LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD = EnvField(
        int,
        transform=lambda v, cfg: limit_token_threshold(
            v, 0.6, cfg.LLM_MAX_TOKEN_PER_MINUTE, cfg.LLM_MAX_TOKEN_PER_REQUEST
        ),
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
