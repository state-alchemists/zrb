"""What a hook is handed and what it answers with.

`HookContext` carries the event, its payload, and the per-event fields Claude Code
defines, so one shape serves every event. `HookResult` carries the verdict, with
`to_claude_json` nesting a tool decision the way Claude Code expects it.
Whether an event may block belongs to `types.BLOCKING_EVENTS`.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import ClassVar

from zrb.llm.capabilities.hook.contracts.types import HookEvent


@dataclass
class HookContext:
    """Claude Code compatible hook context."""

    event: HookEvent
    event_data: object
    session_id: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)

    # Claude Code standard fields
    transcript_path: str | None = None
    cwd: str | None = None
    permission_mode: str = "default"
    hook_event_name: str | None = None  # For compatibility with Claude Code JSON

    # Event-specific fields (populated based on event type)
    prompt: str | None = None  # UserPromptSubmit
    command_name: str | None = None  # Pre/PostCommand — e.g. "/save" or ">"
    command_args: str | None = None  # Pre/PostCommand — text after the token
    command_handled: bool | None = None  # PostCommand — a handler consumed it
    tool_name: str | None = None  # PreToolUse, PostToolUse, etc.
    tool_input: dict[str, object] | None = None
    tool_response: dict[str, object] | None = None
    tool_use_id: str | None = None
    error: str | None = None  # PostToolUseFailure, StopFailure
    error_type: str | None = None  # StopFailure — classified category token
    is_interrupt: bool | None = None
    message: str | None = None  # Notification
    title: str | None = None
    notification_type: str | None = None
    agent_id: str | None = None  # SubagentStart/Stop
    agent_type: str | None = None
    agent_transcript_path: str | None = None
    stop_hook_active: bool | None = None  # Stop
    teammate_name: str | None = None  # TeammateIdle
    team_name: str | None = None
    task_id: str | None = None  # TaskCompleted
    task_subject: str | None = None
    task_description: str | None = None
    trigger: str | None = None  # PreCompact
    custom_instructions: str | None = None
    reason: str | None = None  # SessionEnd
    source: str | None = None  # SessionStart
    model: str | None = None
    permission_suggestions: list[dict[str, object]] | None = None  # PermissionRequest
    last_assistant_message: str | None = None  # Stop
    emotion: str | None = None  # Emotion — "happy", "sad", ...
    emotion_source: str | None = None  # Emotion — "user" or "assistant"

    _JSON_FIELDS: "ClassVar[list[str]]" = [
        "prompt",
        "command_name",
        "command_args",
        "command_handled",
        "tool_name",
        "tool_input",
        "tool_response",
        "tool_use_id",
        "error",
        "error_type",
        "is_interrupt",
        "message",
        "title",
        "notification_type",
        "agent_id",
        "agent_type",
        "agent_transcript_path",
        "stop_hook_active",
        "last_assistant_message",
        "teammate_name",
        "team_name",
        "task_id",
        "task_subject",
        "task_description",
        "trigger",
        "custom_instructions",
        "reason",
        "source",
        "model",
        "permission_suggestions",
        "emotion",
        "emotion_source",
    ]

    def to_claude_json(self) -> dict[str, object]:
        """Convert to Claude Code compatible JSON format."""
        base: dict[str, object] = {
            "session_id": self.session_id,
            "transcript_path": self.transcript_path,
            "cwd": self.cwd,
            "permission_mode": self.permission_mode,
            "hook_event_name": self.hook_event_name or self.event.value,
        }
        for json_field in self._JSON_FIELDS:
            value = getattr(self, json_field, None)
            if value is not None:
                base[json_field] = value
        return base


@dataclass
class HookResult:
    """Claude Code compatible hook result."""

    success: bool = True
    output: str | None = None
    data: dict[str, object] | None = None
    modifications: dict[str, object] = field(default_factory=dict)
    should_stop: bool = False
    # Agent hooks only: how many tool calls the run made. Nothing else observes
    # it, and a judge that makes none has decided to skip.
    tool_calls: int = 0

    @classmethod
    def block(cls, reason: str, additional_context: str | None = None) -> "HookResult":
        """Create a blocking result (exit code 2 in Claude Code)."""
        modifications = {"decision": "block", "reason": reason, "exit_code": 2}
        if additional_context:
            modifications["additionalContext"] = additional_context
        return cls(success=False, should_stop=True, modifications=modifications)

    def to_claude_json(self) -> dict[str, object]:
        """Convert to Claude Code compatible JSON output."""
        result: dict[str, object] = {}

        if self.modifications:
            result.update(self.modifications)

        # A PreToolUse decision arrives flat; Claude expects it nested.
        if "permissionDecision" in result:
            specific: dict[str, object] = {}
            existing = result.get("hookSpecificOutput")
            if isinstance(existing, dict):
                specific.update(existing)
            result["hookSpecificOutput"] = specific
            specific["permissionDecision"] = result.pop("permissionDecision")
            if "permissionDecisionReason" in result:
                specific["permissionDecisionReason"] = result.pop(
                    "permissionDecisionReason"
                )
            if "updatedInput" in result:
                specific["updatedInput"] = result.pop("updatedInput")

        result["success"] = self.success
        if self.output:
            result["output"] = self.output
        if self.data:
            result["data"] = self.data

        if not self.success and self.should_stop:
            result["decision"] = "block"
            if "reason" not in result:
                result["reason"] = self.output or "Blocked by hook"
            if "exit_code" not in result:
                result["exit_code"] = 2
        elif "exit_code" not in result:
            result["exit_code"] = 0

        return result


HookCallable = Callable[[HookContext], Awaitable[HookResult]]
