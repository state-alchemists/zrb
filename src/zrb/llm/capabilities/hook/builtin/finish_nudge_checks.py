"""The finish-nudge gate's free checks: gaps a program can read off the turn.

Each check answers one question the turn's own record settles without a model:
did it leave a background command unread, a todo open, or a claim of verification
with no tool call that could have produced it? A tripped check names the gap, so
the agent fixes that instead of waiting for a judge to find it.

The checks read structure (tool calls, tool returns, the todo store) and, for
the claim check alone, a short list of English phrases. A phrase list that fires
wrongly costs one round trip, so that list is small, skips hedged and negated
sentences, and is documented where it is defined.
"""

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from zrb.llm.capabilities.hook.turn_evidence import turn_tool_names
from zrb.llm.contracts.shared.in_flight_work import (
    list_open_todos,
    list_unread_background_handles,
)

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ModelMessage

#: How many open todos or unread handles a nudge names before saying "and N more".
_MAX_NAMED = 5
#: What a `Shell` call that started a background command returns: its handle.
_HANDLE_RE = re.compile(r"Handle: ([A-Za-z0-9-]+)")
#: Tools whose result can back a claim that something was run, read or checked.
#: The `Run<X>Task` tools zrb generates for task groups count too.
_EVIDENCE_TOOL_NAMES = frozenset(
    {
        "Shell",
        "MonitorProcess",
        "Read",
        "Grep",
        "Glob",
        "LS",
        "AnalyzeFile",
        "AnalyzeCode",
        "DelegateToAgent",
        "GetDelegationResult",
    }
)
#: The claim phrases, English only. Each is a first-person or result-shaped
#: statement that something was verified; precision over recall, since a
#: phrase that fires wrongly costs a round trip and one that misses is still
#: left to the judge. Extend only with a phrase seen in a real false completion.
_CLAIM_PHRASES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # "tests pass", "the build is green", "all checks are passing"
        r"\b(?:all |the |unit |new )?(?:tests?|checks?|ci|build)\s+"
        r"(?:now |all |are all |are |is |have |has )?(?:pass(?:es|ed|ing)?|green)\b",
        # "all green", "all tests green"
        r"\ball (?:(?:tests|checks|ci) )?(?:are )?green\b",
        # "I ran", "I've verified", "I have tested"
        r"\bI(?:'ve| have)? (?:ran|run|verified|confirmed|tested|executed)\b",
        # "verified that", "verified the"
        r"\bverified (?:that|it|this|the)\b",
        # "I merged", "has been pushed", "successfully merged"
        r"\b(?:I(?:'ve| have)?|has been|was|were|is now|successfully) "
        r"(?:merged|pushed)\b",
    )
)
#: A sentence holding one of these is not a flat claim: it denies, conditions,
#: promises, or reports an earlier turn's work, which this turn cannot back.
_HEDGE_RE = re.compile(
    r"\b(?:not|never|no|cannot|unable|without|unless|if|once|until|whether|"
    r"should|would|will|could|can|might|may|earlier|previously|before|prior|"
    r"yesterday)\b|n't",
    re.IGNORECASE,
)
_CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def find_turn_gaps(payload: dict[str, object]) -> list[str]:
    """What the turn left undone that its own record shows, one sentence each.

    Empty when the turn is clean. An answer that ends on a question is waiting
    for the user, so it is not held to unread commands or open todos; its claims
    are still checked.
    """
    turn = payload.get("turn")
    if not isinstance(turn, (list, tuple)) or not turn:
        return []
    answer = _read_answer(payload, turn)
    gaps: list[str] = []
    if not answer.rstrip().endswith(("?", "？")):
        gaps.extend(_find_unread_background_gap(turn))
        gaps.extend(_find_open_todo_gap(turn))
    gaps.extend(_find_unbacked_claim_gap(answer, turn))
    return gaps


def _read_answer(payload: dict[str, object], turn: Sequence["ModelMessage"]) -> str:
    """The turn's final answer: the payload's output, else the last text reply."""
    output = payload.get("output")
    if isinstance(output, str) and output.strip():
        return output
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelResponse, TextPart

    for message in reversed(turn):
        if not isinstance(message, ModelResponse):
            continue
        texts = [p.content for p in message.parts if isinstance(p, TextPart)]
        if texts:
            return "\n".join(texts)
    return ""


def _find_unread_background_gap(turn: Sequence["ModelMessage"]) -> list[str]:
    """A background command this turn started has finished and nobody read it.

    A handle the turn passed to `MonitorProcess` is read (or killed) as far as
    this check can tell; one still running never gets here, because the gate
    passes a turn with work in flight before any check.
    """
    started = _read_started_handles(turn)
    if not started:
        return []
    monitored = _read_monitored_handles(turn)
    unread = [
        handle
        for handle in list_unread_background_handles()
        if handle in started and handle not in monitored
    ]
    if not unread:
        return []
    names = ", ".join(f"'{handle}'" for handle in unread[:_MAX_NAMED])
    return [
        f"Background command(s) {names} started in this turn have finished and "
        "their output was never read. Read it with MonitorProcess(handle=...) and "
        "report what it shows before you call the job done."
    ]


def _find_open_todo_gap(turn: Sequence["ModelMessage"]) -> list[str]:
    """This turn wrote a todo list and its items are not all completed or cancelled.

    Only a turn that called `TodoWrite` is held to the list: an item left over
    from an earlier turn is not this turn's to finish.
    """
    if "TodoWrite" not in turn_tool_names(turn):
        return []
    open_todos = list_open_todos()
    if not open_todos:
        return []
    shown = "; ".join(todo.strip() for todo in open_todos[:_MAX_NAMED])
    more = len(open_todos) - _MAX_NAMED
    tail = f" (and {more} more)" if more > 0 else ""
    return [
        f"Your todo list still has open items: {shown}{tail}. Finish them, or "
        "mark each `completed` or `cancelled` with TodoWrite and say why, "
        "before you call the job done. An item that waits on a process outside "
        "this turn (CI, a review, a deploy) needs a background command watching "
        "it, so the session wakes when it ends. An item waiting on the user's "
        "word needs no watcher: mark it `cancelled` and say what it waits for."
    ]


def _find_unbacked_claim_gap(answer: str, turn: Sequence["ModelMessage"]) -> list[str]:
    """The answer claims a verification and no tool call in the turn could back it."""
    if _has_evidence_tool_call(turn):
        return []
    claim = _read_first_claim(answer)
    if claim is None:
        return []
    return [
        f'Your answer says "{claim}" but this turn called no tool that could '
        "show it (no Shell, Read, Grep or similar). Run the check now and report "
        "its real output, or say plainly that it was not run."
    ]


def _has_evidence_tool_call(turn: Sequence["ModelMessage"]) -> bool:
    """Whether the turn called a tool whose result can back a verification claim."""
    return any(
        name in _EVIDENCE_TOOL_NAMES
        or (name.startswith("Run") and name.endswith("Task"))
        for name in turn_tool_names(turn)
    )


def _read_first_claim(answer: str) -> str | None:
    """The first flat verification claim in *answer*, or None.

    Code, quotes and questions are not the agent's claim, and a hedged sentence
    (see `_HEDGE_RE`) is not a flat one.
    """
    prose = _INLINE_CODE_RE.sub(" ", _CODE_BLOCK_RE.sub(" ", answer))
    for sentence in _SENTENCE_SPLIT_RE.split(prose):
        text = sentence.strip()
        if not text or text.startswith(">") or text.endswith("?"):
            continue
        if _HEDGE_RE.search(text):
            continue
        for phrase in _CLAIM_PHRASES:
            match = phrase.search(text)
            if match:
                return match.group(0)
    return None


def _read_started_handles(turn: Sequence["ModelMessage"]) -> set[str]:
    """Handles `Shell` returned in this turn for a command it left in the background."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, ToolReturnPart

    handles: set[str] = set()
    for message in turn:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if isinstance(part, ToolReturnPart) and part.tool_name == "Shell":
                handles.update(_HANDLE_RE.findall(str(part.content)))
    return handles


def _read_monitored_handles(turn: Sequence["ModelMessage"]) -> set[str]:
    """Handles this turn passed to `MonitorProcess`, to read or to kill."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelResponse, ToolCallPart

    handles: set[str] = set()
    for message in turn:
        if not isinstance(message, ModelResponse):
            continue
        for part in message.parts:
            if not isinstance(part, ToolCallPart) or part.tool_name != "MonitorProcess":
                continue
            handle = part.args_as_dict().get("handle")
            if isinstance(handle, str):
                handles.add(handle)
    return handles
