"""The vocabulary the usage and request logs share: kinds, components, limits."""

_MONTH_FORMAT = "%Y-%m"
_FILE_PREFIX = "usage-"
_FILE_SUFFIX = ".jsonl"
_INT_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "requests",
    "tool_calls",
    "unmeasured_requests",
)
# A tool return that did not succeed: it raised, or asked the model to retry.
_FAILED_OUTCOMES = ("failed", "retried")
# What closes a tool call: its own return, or the older retry prompt a provider
# wrote before pydantic-ai folded retries into `ToolReturnPart(outcome="retried")`.
_ANSWERING_KINDS = ("tool-return", "retry-prompt")
# Record field -> `RunUsage` attribute, where the two names differ.
_USAGE_ATTR = {"reasoning_tokens": "output_reasoning_tokens"}
# What kind of work a line accounts for. A record of an unknown kind still counts
# as a turn: a reader that drops what it does not recognise would lose tokens the
# user paid for, which is worse than filing them one section too wide.
KIND_TURN = "turn"
"""One agent round: what a conversation's turn consumed."""
KIND_SUMMARIZATION = "summarization"
"""One compaction: what replacing a history with a summary consumed."""

# Which model call a line belongs to. `kind` says *when* the work happened and
# this says *who* spent the tokens; a compaction is both, a hook's review is
# neither. The vocabulary is deliberately short: a component earns a name when a
# reader would act differently on seeing it in `/usage`, not because it is a
# distinct module. `COMPONENT_OTHER` is the honest name for a call site nobody
# has tagged yet — never drop such a line, which would lose tokens the user paid
# for.
COMPONENT_MAIN = "main_agent"
"""The conversation's own rounds."""
COMPONENT_SUMMARIZER = "summarizer"
"""One compaction, whole."""
COMPONENT_HOOK = "hook_agent"
"""An AGENT-type hook: the memory reviewer, the finish-nudge judge, the week note."""
COMPONENT_AUTO_NAMER = "auto_namer"
"""The topic slug a conversation gets after its first message."""
COMPONENT_SHELL_JUDGE = "shell_judge"
"""The approval judge (ADR-0062)."""
COMPONENT_SUBAGENT = "subagent"
"""A delegated sub-agent's own rounds."""
COMPONENT_SPEECH_REPAIR = "speech_repair"
"""The line written for a reply that marked no `<spoken>` block."""
COMPONENT_ANALYZE_FILE = "analyze_file"
"""`AnalyzeFile`: the extractor one file's answer is written from."""
COMPONENT_ANALYZE_CODE = "analyze_code"
"""`AnalyzeCode`: the extractor and summarizer a repository pass is made of."""
COMPONENT_WEB_FETCH = "web_fetch"
"""`WebFetch`: the summarizer that reads a fetched page down to its content."""
COMPONENT_ATTACHMENT = "attachment"
"""The multimodal model describing a binary the main model cannot read."""
COMPONENT_DICTATION = "dictation"
"""The multimodal backend turning a recording into text."""
COMPONENT_OTHER = "other"
"""A call site that is not tagged yet."""

# A line with no component names it by kind: only the summarizer wrote a
# compaction line, and the turn runner wrote every other one.
_LEGACY_COMPONENT = {
    KIND_SUMMARIZATION: COMPONENT_SUMMARIZER,
}

# Why a compaction ran, as its record spells it. `LIMIT_TOKEN` and
# `LIMIT_MESSAGE` can appear together: a history can cross both checks at once.
COMPACTION_FORCED = "forced"
"""A person asked for it (`/compress`); no limit was reached."""
COMPACTION_IDLE = "idle"
"""The chat went quiet near its trigger (`LLM_IDLE_COMPACTION_DELAY_MINUTES`)."""
LIMIT_TOKEN = "token"
LIMIT_MESSAGE = "message"
LIMIT_BOTH = "token and message"
