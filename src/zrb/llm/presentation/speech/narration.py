"""Spoken tool-call approval narration and prompt-staleness predicates."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.presentation.speech.progress import describe_purpose
from zrb.llm.presentation.speech.text import fill_template, match_tool_phrase

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI


def is_answered_since(ui: "AnyUI | None", asked_at: float) -> Callable[[], bool]:
    """Return a predicate checking whether *ui* answered a prompt shown at or after *asked_at*."""

    def is_answered() -> bool:
        return ui is not None and ui.input.is_prompt_answered_since(asked_at)

    return is_answered


def describe_tool_call(
    tool: str | None,
    args: dict[str, Any] | str | None,
    message: str | None = None,
    target_keys: list[str] | None = None,
    target_max_chars: int | None = None,
    actions: dict[str, str] | None = None,
) -> str:
    """Format a spoken approval request from *message* with ``{action}`` and ``{target}``."""
    if message is None:
        message = CFG.LLM_SPEECH_APPROVAL_MESSAGE
    if target_keys is None:
        target_keys = CFG.LLM_SPEECH_APPROVAL_TARGET_KEYS
    if target_max_chars is None:
        target_max_chars = CFG.LLM_SPEECH_APPROVAL_TARGET_MAX_CHARS
    if actions is None:
        actions = CFG.LLM_SPEECH_APPROVAL_ACTIONS
    action = match_tool_phrase(tool, actions)
    if action is None:
        action = tool or ""
    target = _get_spoken_target(args, target_keys, target_max_chars)
    return fill_template(message, action=action, target=target)


def _get_spoken_target(
    args: dict[str, object] | str | None, target_keys: list[str], max_chars: int
) -> str:
    if max_chars <= 0:
        return ""
    value = describe_purpose(args)
    if value is None:
        arguments = args if isinstance(args, dict) else {}
        for key in target_keys:
            candidate = arguments.get(key)
            if isinstance(candidate, str) and candidate.strip():
                value = candidate.strip()
                break
    if not value:
        return ""
    return " " + value[:max_chars]
