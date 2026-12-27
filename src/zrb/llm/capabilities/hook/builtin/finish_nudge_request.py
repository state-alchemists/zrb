"""What the finish-nudge judge reads below the turn: the ask, notes and files."""

import re

from zrb.llm.capabilities.hook.builtin.finish_nudge_goal import describe_goal_for_judge

# A user-prompt part the system wrote: zrb's own `[SYSTEM ...]` markers, and the
# sensing plugins' `[nudge 12:00, not typed by the user]`.
_SYSTEM_NOTE_RE = re.compile(
    r"\s*(?:\[SYSTEM[\] ]|\[[^\]\n]*not typed by the user[^\]\n]*\])"
)


def create_judge_request(payload: dict[str, object]) -> str:
    """What the judge reads below the turn: where the job starts, and what
    the conversation does not show.

    The answer and the tool calls are already above it, whole, so they are not
    repeated. The job is: a long conversation holds many asks, and the judge
    must know which one the turn was answering.
    """
    asked = _read_last_user_text(payload.get("turn"))
    if not asked:
        return ""
    changed = _join_changed_paths(payload.get("changed_paths"))
    return (
        f"The turn to judge began with this message:\n\n{asked}\n\n"
        f"{_describe_notes_and_goal(payload)}"
        f"Files written through the file tools: {changed or 'none'}"
    )


def _describe_notes_and_goal(payload: dict[str, object]) -> str:
    """The system notes beside the ask and the goal the turn is held to, as
    sections ending in a blank line, or "" when there are neither."""
    goal = describe_goal_for_judge(payload)
    goal_section = f"The goal this turn is held to:\n\n{goal}\n\n" if goal else ""
    notes = _read_system_notes_beside_user_text(payload.get("turn"))
    notes_section = (
        "A system note arrived in the same message. The user did not write it, "
        "and the job is what the user asked, not the note's errand:\n\n"
        f"{notes}\n\n"
        if notes
        else ""
    )
    return f"{notes_section}{goal_section}"


def count_typed_messages(turn: object) -> int:
    """How many requests in *turn* carry words the user typed.

    A message the user sends mid-turn joins the running turn instead of starting
    a new one, and it can change the job. The gate counts these so a turn the
    user has spoken into again gets its checks again.
    """
    from zrb.llm.contracts.types import (  # lazy: zrb internal (heavy via transitive)
        ModelRequest,
        UserPromptPart,
    )

    if not isinstance(turn, (list, tuple)):
        return 0
    return sum(
        1
        for message in turn
        if isinstance(message, ModelRequest)
        and any(
            isinstance(part, UserPromptPart) and _is_typed(part.content)
            for part in getattr(message, "parts", [])
        )
    )


def _is_typed(content: object) -> bool:
    """Whether a user-prompt part's content is words the user typed.

    A message with an attachment arrives as a list whose text item carries the
    words, so a list counts by its first text.
    """
    if not isinstance(content, str):
        content = (
            next((item for item in content if isinstance(item, str)), "")
            if isinstance(content, (list, tuple))
            else ""
        )
    return bool(content.strip()) and not _SYSTEM_NOTE_RE.match(content)


def _read_last_user_text(turn: object) -> str:
    """What the user asked in this turn, or ""; a turn with only system notes
    takes them as the ask, since the system's errand is then the whole job."""
    typed, notes = _split_last_request_texts(turn)
    return "\n".join(typed or notes).strip()


def _read_system_notes_beside_user_text(turn: object) -> str:
    """The system notes that arrived with words the user typed, else ""."""
    typed, notes = _split_last_request_texts(turn)
    return "\n".join(notes).strip() if typed else ""


def _split_last_request_texts(turn: object) -> tuple[list[str], list[str]]:
    """The last request's text parts as ``(typed, system_notes)``.

    A nudge can arrive in the same request as what the user typed. Joined, the
    two read as one ask, and the judge held the answer to the nudge's errand
    when the user had said something else.
    """
    from zrb.llm.contracts.types import (  # lazy: zrb internal (heavy via transitive)
        ModelRequest,
        UserPromptPart,
    )

    if not isinstance(turn, (list, tuple)):
        return [], []
    for message in reversed(turn):
        if not isinstance(message, ModelRequest):
            continue
        texts = [
            part.content.strip()
            for part in getattr(message, "parts", [])
            if isinstance(part, UserPromptPart) and isinstance(part.content, str)
        ]
        if texts:
            notes = [t for t in texts if _SYSTEM_NOTE_RE.match(t)]
            return [t for t in texts if t not in notes], notes
    return [], []


def _join_changed_paths(paths: object) -> str:
    """The payload's written paths as one line; the payload is not trusted."""
    if not isinstance(paths, (list, tuple)):
        return ""
    return ", ".join(path for path in paths if isinstance(path, str))
