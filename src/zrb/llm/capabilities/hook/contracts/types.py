"""The hook vocabulary: the events, the three hook kinds, and how a matcher compares.

`BLOCKING_EVENTS` is the subset where an exit-2 answer halts the remaining hooks;
elsewhere a block is ignored, as in Claude Code. What a hook is handed, and what
it answers with, belongs to `interface`.
"""

from enum import Enum


class HookEvent(str, Enum):
    """Hook events that are actually fired during execution."""

    SESSION_START = "SessionStart"
    USER_PROMPT_SUBMIT = "UserPromptSubmit"
    # zrb-specific: bracket a UI command (any configured token, not just "/").
    # PreCommand fires before dispatch and may block it; PostCommand fires
    # after a recognized command ran. (Claude Code has no equivalent hook.)
    PRE_COMMAND = "PreCommand"
    POST_COMMAND = "PostCommand"
    PRE_TOOL_USE = "PreToolUse"
    POST_TOOL_USE = "PostToolUse"
    POST_TOOL_USE_FAILURE = "PostToolUseFailure"
    # Fired when the agent waits for the user to approve a tool call.
    PERMISSION_REQUEST = "PermissionRequest"
    # Fired when that wait ends and the answer is known: approved, denied, or neither (the
    # channel gave no verdict and the policy answers instead). Observe-only; it carries
    # {"tool": name, "approved": True | False | None}. Nothing else reports this moment —
    # PermissionRequest fires before the question is shown, PostToolUse only once the tool ran.
    PERMISSION_RESOLVED = "PermissionResolved"
    NOTIFICATION = "Notification"
    STOP = "Stop"
    # Fired when a turn ends on an unrecoverable API error (observe-only).
    STOP_FAILURE = "StopFailure"
    PRE_COMPACT = "PreCompact"
    # Fired after history summarization completes (mirror of PreCompact).
    POST_COMPACT = "PostCompact"
    SESSION_END = "SessionEnd"
    # zrb-specific: the chat has sat quiet for `LLM_IDLE_COMPACTION_DELAY_MINUTES`
    # after a turn, once per quiet spell (observe-only).
    IDLE = "Idle"
    # Fired around sub-agent delegation, on the parent run's hook manager.
    SUBAGENT_START = "SubagentStart"
    SUBAGENT_STOP = "SubagentStop"
    # zrb-specific: an emotion read from the user's prompt or the model's
    # reply, under `enable_emotion` (observe-only).
    EMOTION = "Emotion"

    @classmethod
    def from_claude_string(cls, value: str) -> "HookEvent":
        """Convert Claude Code string to HookEvent enum."""
        try:
            return cls(value)
        except ValueError:
            upper_value = value.upper()
            for event in cls:
                if event.value.upper() == upper_value:
                    return event
            raise ValueError(f"Unknown hook event: {value}")


# Events where an exit-2 / decision="block" result halts the remaining hooks.
# Elsewhere a block is ignored, as in Claude Code.
BLOCKING_EVENTS: "frozenset[HookEvent]" = frozenset(
    {
        HookEvent.USER_PROMPT_SUBMIT,
        HookEvent.PRE_COMMAND,
        HookEvent.PRE_TOOL_USE,
        HookEvent.POST_TOOL_USE,
        HookEvent.PERMISSION_REQUEST,
        HookEvent.STOP,
        HookEvent.PRE_COMPACT,
    }
)


class HookType(str, Enum):
    COMMAND = "command"
    PROMPT = "prompt"
    AGENT = "agent"


class MatcherOperator(str, Enum):
    EQUALS = "equals"
    NOT_EQUALS = "not_equals"
    CONTAINS = "contains"
    REGEX = "regex"
    GLOB = "glob"
    STARTS_WITH = "starts_with"
    ENDS_WITH = "ends_with"

    @classmethod
    def from_claude_pattern(cls, pattern: str) -> "MatcherOperator":
        """Determine matcher operator from Claude Code pattern."""
        if pattern == "*" or pattern == "":
            return cls.GLOB
        elif "*" in pattern or "?" in pattern or "[" in pattern:
            return cls.GLOB
        elif pattern.startswith("^") or pattern.endswith("$") or ".*" in pattern:
            return cls.REGEX
        else:
            return cls.EQUALS
