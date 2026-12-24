"""Interactive user-question tool.

In non-interactive mode the tool returns a `[SYSTEM SUGGESTION]` that forbids
a retry, so it never blocks on stdin or loops. The flag is the
`interactive_mode` ContextVar in `ambient_state.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, cast

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import get_run_hook_manager
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.wrapper import tool_safe_async
from zrb.llm.capabilities.tool_call.always_approve import register_always_auto_approve
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import get_interactive_mode
from zrb.llm.contracts.util.choice_spec_format import get_option_label

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI, ChoiceOption, ChoiceSpec


@tool_safe_async
async def ask_user_question(
    questions: Annotated[
        list[dict[str, object]],
        Field(
            description=(
                "One or more questions to ask. Each entry must have: "
                "`question` (str) the question text; `options` (list[dict]) "
                "each with `label` (str) and optional `description` (str), "
                "plus `recommended` (bool, optional) True on the option you "
                "advise; `multi_select` (bool, optional, default False) True "
                "to allow multiple selections; `header` (str, optional) short "
                "label (≤12 chars) shown as a chip; `context` (str, optional) "
                "the few facts the user needs in order to answer, as short "
                "plain markdown — the panel shows it above the question, so "
                "the user need not scroll back to the conversation."
            )
        ),
    ],
) -> str:
    """
    Ask the user one or more structured multiple-choice questions and return the answers.

    Use it when the choice is the user's to make and a wrong guess would waste
    the work — which of two designs, whether to spend the effort, which of
    several open threads to take up — and when you can list the options well
    enough to offer them. Do not use it for what the conversation already
    answers, for a lookup a tool can do, or to confirm a step you were already
    asked to take.

    The user may also type free-form text instead of selecting a labeled option;
    that text is returned verbatim.

    Returns: a structured string listing each question's answer.

    Non-interactive mode: returns a `[SYSTEM SUGGESTION]` error directing the
    model to either decide and continue or stop and report the open choice.
    Never blocks on stdin in that mode.
    """
    if not get_interactive_mode():
        return (
            "[SYSTEM SUGGESTION]: AskUserQuestion is unavailable in non-interactive "
            "mode. Do not call it again this turn. Pick one: (a) make your best "
            "judgement from the conversation so far, name the assumption, and "
            "continue; or (b) if a wrong pick would waste the work, stop and "
            "report the choice you could not make."
        )
    if not questions:
        return (
            "Error: no questions provided. "
            "[SYSTEM SUGGESTION]: provide at least one question with `question` "
            "and `options` keys, or do not call this tool."
        )
    ui = get_current_ui()
    if ui is None:
        return (
            "[SYSTEM SUGGESTION]: No UI is available to render the question. "
            "Do not call it again this turn. Either make your best judgement, "
            "name the assumption, and continue, or stop and report the choice "
            "you could not make."
        )
    invalid_message = _find_invalid_question_message(questions)
    if invalid_message is not None:
        return invalid_message
    # Auto-approved, so this is the only "needs your input" signal hooks get.
    await _notify_question_pending(questions)
    return await _collect_answers(ui, questions)


def create_choice_spec(idx: int, total: int, q: dict[str, object]) -> "ChoiceSpec":
    """Build the widget spec for question *q*.

    `ask_user_question` has already checked both keys are present and that
    `options` is non-empty, so they are read directly here.
    """
    return {
        "question": cast(str, q["question"]),
        # Options go through verbatim: a UI may render any per-option key.
        "options": cast("list[ChoiceOption]", q["options"]),
        "context": str(q.get("context") or ""),
        "multi_select": bool(q.get("multi_select")),
        "header": _question_header(q),
        "index": idx,
        "total": total,
    }


def _find_invalid_question_message(questions: list[dict[str, object]]) -> str | None:
    for idx, q in enumerate(questions):
        missing = [key for key in ("question", "options") if key not in q]
        if missing:
            return (
                f"Error: questions[{idx}] missing required keys: {missing}. "
                "[SYSTEM SUGGESTION]: each question needs `question` and `options`."
            )
        if not q.get("options"):
            return (
                f"Error: questions[{idx}].options is empty. "
                "[SYSTEM SUGGESTION]: provide at least two options or do not ask."
            )
    return None


async def _collect_answers(ui: "AnyUI", questions: list[dict[str, object]]) -> str:
    total = len(questions)
    answers: list[str] = []
    for idx, q in enumerate(questions, start=1):
        spec = create_choice_spec(idx, total, q)
        try:
            raw = await ui.picker.ask_user_choice(spec)
        except (KeyboardInterrupt, EOFError):
            return (
                "[SYSTEM SUGGESTION]: User cancelled the question prompt. "
                "Stop and report what you've done so far."
            )
        resolved = _resolve_answer(q, raw)
        answers.append(f"Q{idx} ({_question_header(q)}): {resolved}")
    return "\n".join(answers)


async def _notify_question_pending(questions: list[dict[str, object]]) -> None:
    """Fire an ``elicitation_dialog`` Notification (best-effort).

    Claude-compatible consumers suppress a Notification with no type.
    """
    try:
        await get_run_hook_manager().execute_hooks(
            HookEvent.NOTIFICATION,
            {"questions": questions},
            message="Waiting for your answer to a question",
            notification_type="elicitation_dialog",
        )
    except Exception as e:
        CFG.LOGGER.debug(f"Notification hook for ask failed: {e}")


def _question_header(q: dict[str, object]) -> str:
    """The chip label: the question's `header`, else its text cut to 40 characters."""
    header = q.get("header")
    if header:
        return str(header)
    return str(q.get("question") or "").strip().rstrip("?")[:40]


def _resolve_answer(q: dict[str, object], raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return "(no answer)"
    options = cast("list[ChoiceOption]", q["options"])
    labels = [get_option_label(option, i) for i, option in enumerate(options)]
    if raw in labels:
        return raw
    if q.get("multi_select"):
        return _resolve_multi_answer(raw, labels)
    picked = _pick_option_label(raw, labels)
    return picked if picked is not None else raw


def _resolve_multi_answer(raw: str, labels: list[str]) -> str:
    parts = [p for p in raw.split(",") if p.strip()]
    picked_labels = [_pick_option_label(p, labels) for p in parts]
    resolved = [lbl for lbl in picked_labels if lbl is not None]
    if resolved and len(resolved) == len(picked_labels):
        return ", ".join(resolved)
    return raw


def _pick_option_label(token: str, labels: list[str]) -> str | None:
    token = token.strip()
    if token in labels:
        return token
    if not token.isdigit():
        return None
    index = int(token) - 1
    if 0 <= index < len(labels):
        return labels[index]
    return None


ask_user_question.__name__ = "AskUserQuestion"
tag(ask_user_question, Capability.META)

# The question itself is the user interaction; an approval prompt would be redundant.
register_always_auto_approve("AskUserQuestion")
