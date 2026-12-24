"""Where a history may be sliced into whole turns, and what each message costs to keep."""

from dataclasses import dataclass, replace
from typing import Any, TypeVar

_MessageT = TypeVar("_MessageT")


def is_turn_start(msg: Any) -> bool:
    """Identify start of a new user interaction (User Prompt without non-output Tool Return).

    A voice turn ends with the `final_result` acknowledgement request, so the
    next turn's prompt is merged into that request to keep roles alternating.
    That acknowledgement closes the prior turn rather than carrying a mid-turn
    tool result, so a request holding only output-tool returns beside a user
    prompt still starts a turn.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, ToolReturnPart, UserPromptPart
    from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME

    if not isinstance(msg, ModelRequest):
        return False
    has_user = any(isinstance(p, UserPromptPart) for p in msg.parts)
    has_non_output_return = any(
        isinstance(p, ToolReturnPart)
        and getattr(p, "tool_name", None) != OUTPUT_TOOL_NAME
        for p in msg.parts
    )
    return has_user and not has_non_output_return


def remove_leading_output_returns(messages: list[_MessageT]) -> list[_MessageT]:
    """Strip output-tool acknowledgements from the opening message of a sliced history.

    When trimming or dropping oldest turns lands on a merged voice-turn
    boundary, the new opening request still carries the dropped turn's
    `final_result` return ahead of the kept turn's prompt. Removing it keeps
    the slice free of an orphaned tool return before any sanitizer runs.
    """
    if not messages:
        return messages
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, ToolReturnPart
    from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME

    head = messages[0]
    if not isinstance(head, ModelRequest):
        return messages
    kept = [
        part
        for part in head.parts
        if not (
            isinstance(part, ToolReturnPart)
            and getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME
        )
    ]
    if not kept or len(kept) == len(head.parts):
        return messages
    return [replace(head, parts=kept), *messages[1:]]


@dataclass(frozen=True)
class HistoryTokenCosts:
    """Per-message token costs of a history, plus its movable instruction window.

    ``last_instruction[i]`` is the index of the instruction a request at ``i``
    would carry, or -1 when none is left; the active instruction's cost moves
    as old messages are pruned from the front.
    """

    body: list[int]
    instruction: list[int]
    last_instruction: list[int]

    def body_total(self, start: int) -> int:
        """Body cost of every message from *start* on."""
        return sum(self.body[start:])

    def instruction_cost_at(self, from_index: int) -> int:
        """Cost of the instruction window that is active from *from_index* on."""
        last = self.last_instruction[from_index]
        return self.instruction[last] if last >= 0 else 0

    def total_from(self, start: int) -> int:
        """Body plus active instruction cost of the history suffix from *start*."""
        return self.body_total(start) + self.instruction_cost_at(start)
