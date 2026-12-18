"""The built-in finish-nudge gate: a synchronous Stop hook, on by default.

It asks the question an author is the worst judge of: did this turn finish the
job? A fresh-context judge reads what the user asked, the answer given, and a
digest of what the turn actually did, then answers `done`, `unfinished` or
`not-mine`. `unfinished` blocks the Stop once, naming the missing step.

The decision is the judge's alone: a regex reads English only and matches only
the shapes someone listed, while one judge reading the turn costs more and
answers in the turn's own language.
"""

import asyncio
import dataclasses
import re
import time
from collections import OrderedDict
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, field_validator

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.agent_hook_registry import get_agent_hook_builder
from zrb.llm.capabilities.hook.contracts.interface import (
    HookCallable,
    HookContext,
    HookResult,
)
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.hook.hook_setting import resolve_hook_model
from zrb.llm.capabilities.sandbox.policy import resolved_writable_roots
from zrb.llm.capabilities.sandbox.state import get_effective_sandbox_policy
from zrb.llm.contracts.shared.ambient_state import (
    get_current_chat_session_id,
    get_current_tool_session,
    get_session_ownership_key,
)
from zrb.llm.contracts.shared.goal_store import (
    GOAL_TOOL_NAMES,
    Goal,
    goal_manager,
    goal_text_line,
)
from zrb.llm.contracts.shared.prompt_text import get_prompt

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.contracts.shared.request_fork import RequestSnapshot
    from zrb.llm.engine.agent.types import ToolCallPart

_NAME = "finish-nudge"
#: Slack for the executor's own timeout past the hook's deadline.
_EXECUTOR_GRACE_SECONDS = 30
#: The judge may read the code an answer makes a claim about, and nothing more.
_JUDGE_TOOLS = ["Read", "Grep", "Glob"]
# Arrives as the turn's next user prompt, so the text says whose voice it is.
_BLOCK_PREFIX = (
    "[SYSTEM FINISH-NUDGE] The job you were given is not finished. Take the step "
    "named below, then give your complete final answer again — it replaces the "
    "previous one."
)
_VERDICTS = ("done", "unfinished", "not-mine")
"""The words `_verdict` matches. Kept beside the schema below rather than read
out of it: the reader is what a text answer goes through, and a hook that names
no shape never builds the model at all."""


class FinishVerdict(BaseModel):
    """The judge's answer, shaped by the model call rather than read out of prose.

    A judge answering in prose sometimes spends two thousand tokens on what it
    saw and never says the word; asked for a shape, the same model answers in
    one. The shape is the point: a reply that does not fit it is a failed call
    the gate can see, not prose it has to guess at.
    """

    #: The words are written out because a schema has to be literal to be
    #: generated; `test_the_shape_names_the_words_the_gate_reads` holds them to
    #: `_VERDICTS`, so the reader and the schema cannot name different words.
    verdict: Literal["done", "unfinished", "not-mine"]
    """The three words above and no fourth: the gate is built on them, so a
    fourth word would be one nothing downstream reads."""

    detail: str = ""
    """What is missing, or why the turn is not the gate's, in one sentence."""

    @field_validator("verdict", mode="before")
    @classmethod
    def _as_the_word_asked_for(cls, value: object) -> object:
        """`Unfinished.` and ` unfinished ` are the word the prompt asked for.

        The text path already reads through emphasis and a trailing full stop,
        so a model that answers in shape should not fail where prose passes.
        """
        if isinstance(value, str):
            return value.strip().strip(".*`_ ").lower()
        return value


def register_finish_nudge_hook(manager: "HookManager") -> None:
    """Hook factory: register the gate on *manager* when it is switched on."""
    if not CFG.LLM_FINISH_NUDGE_ENABLED:
        return
    config = HookConfig(
        name=_NAME,
        events=[HookEvent.STOP],
        type=HookType.AGENT,
        config=AgentHookConfig(
            system_prompt=get_prompt("finish_nudge"), tools=_JUDGE_TOOLS
        ),
        # The hook enforces `LLM_FINISH_NUDGE_TIMEOUT` itself; the executor's
        # timeout sits past it so a slow judge reads as timed out, not failed.
        timeout=CFG.LLM_FINISH_NUDGE_TIMEOUT + _EXECUTOR_GRACE_SECONDS,
    )
    manager.add_hook(create_finish_nudge_hook(), [HookEvent.STOP], config)


def create_finish_nudge_hook() -> HookCallable:
    """The gate. Blocks a given turn at most once, keyed by the payload `turn_id`.

    A turn that ends mid-continuation keeps its entry, so at most
    `CFG.LLM_FINISH_NUDGE_MAX_TRACKED_TURNS` are held, oldest dropped first. A
    second block could only report what the first one did, and a judge that must
    insist twice has already lost. Sub-agent runs are skipped: the parent turn is
    what the user asked.
    """
    nudged: OrderedDict[str, None] = OrderedDict()

    async def finish_nudge(context: HookContext) -> HookResult:
        payload = context.event_data if isinstance(context.event_data, dict) else {}
        if payload.get("nested_run"):
            return HookResult()
        # Waiting is not unfinished: a shell, a delegated agent or a queued
        # message still in flight opens the next turn by itself, so neither the
        # goal nor the judge has anything to add — and a goal asked first would
        # resume the turn against the very work it is waiting on, spending one
        # of its rounds to say so.
        if _is_work_in_flight(payload):
            return HookResult()
        # The goal is asked before the turn is looked up in `nudged`, and its
        # answer is returned without being recorded there: its rounds are its
        # own budget, and the once-per-turn rule below is the judge's. Two rounds
        # in one turn are what `max_rounds` means; a judge that must insist twice
        # is what the rule is for.
        goal_block = _block_for_open_goal(payload)
        if goal_block is not None:
            return goal_block
        turn = str(payload.get("turn_id") or payload.get("run_scope") or "")
        if turn and turn in nudged:
            return HookResult()
        result = await _nudge(context, payload)
        if result.modifications.get("decision") == "block":
            nudged[turn] = None
            while len(nudged) > max(CFG.LLM_FINISH_NUDGE_MAX_TRACKED_TURNS, 1):
                nudged.popitem(last=False)
        return result

    return finish_nudge


async def _nudge(context: HookContext, payload: dict[str, object]) -> HookResult:
    """Nudge the turn in *payload* for the judge's verdict, else pass."""
    report = await _judge(context, payload)
    verdict, detail = _verdict(report)
    if verdict != "unfinished":
        # A pass is silent: this hook runs on every Stop, and a result carrying
        # "nothing to report" is what every other reader of the list has to
        # learn to ignore.
        return HookResult()
    return HookResult.block(f"{_BLOCK_PREFIX}\n\n{detail or report}")


def _is_work_in_flight(payload: dict[str, object]) -> bool:
    """True while what this turn started is still running or still unread.

    A turn that ends with work in flight is *waiting*, not unfinished: a
    background shell wakes the session when it exits, a delegated agent is
    announced in the next turn's live context, and a queued message starts the
    next turn by itself. Asking a judge about that spends a model call to learn
    what the next turn already says, and the only honest answer it could give is
    "wait" — so the gate says it for free.

    The queue is read from the payload, not from the UI: this hook runs in a
    pool thread whose context carries no UI on purpose
    (`_copy_context_for_hook`), so a gate that asked the UI would always see
    none.
    """
    if payload.get("queued_message"):
        return True
    # lazy: heavy — a Stop hook runs on every turn, and these two registries
    # pull the background-tool stack with them; a turn with nothing in flight
    # should not pay for the import.
    from zrb.llm.capabilities.tool.delegate.background import get_background_registry
    from zrb.llm.capabilities.tool.shell.background.registry import (
        get_shell_background_registry,
    )

    if get_shell_background_registry().has_live_process(get_current_chat_session_id()):
        return True
    owner = get_session_ownership_key(get_current_tool_session())
    return get_background_registry().has_live_handle(owner)


def _block_for_open_goal(payload: dict[str, object]) -> HookResult | None:
    """Hold the turn to this session's open goal, or None to let the judge decide.

    An open goal inside its round budget is a completion contract a program can
    read: the turn continues without a fresh-context model call. Once the goal
    is complete, blocked, or out of rounds, the judge is the only reader left,
    so the gate falls through to it unchanged.

    A goal holds one turn and its continuations, not the session. The payload's
    `turn_id` is the runner's own cursor for the turn, so a hook's block keeps
    it and the user's next message gets a new one — which is what keeps a goal
    abandoned at round one of three from taking a turn that starts on something
    else an hour later. The first Stop after the goal was written stamps it with
    its own turn; an ownerless goal is otherwise indistinguishable from one this
    turn wrote.

    A turn whose whole work was writing or reading the contract is let through
    too: there is nothing yet to continue, and holding it would ask the model to
    carry on with a job it was only asked to write down.
    """
    # The key the goal tools and the live-context line use, not the payload's
    # `run_scope`: that names the conversation, which a one-shot task leaves as
    # a fresh random value while the tool session stays the context's session.
    session_name = get_current_tool_session()
    goal = goal_manager.get_open_goal(session_name)
    if goal is None or goal["rounds_used"] >= goal["max_rounds"]:
        return None
    turn_id = _turn_id(payload)
    if goal["turn_id"] and turn_id and goal["turn_id"] != turn_id:
        return None
    if not goal["turn_id"] and turn_id:
        goal_manager.set_turn(session_name, turn_id)
    if _is_goal_only_turn(payload):
        return None
    charged = goal_manager.increment_rounds(session_name, turn_id)
    if charged is None:
        return None
    # The badge is not drawn here: this hook runs in a pool thread whose context
    # carries no UI on purpose (`_copy_context_for_hook`), so a refresh would
    # find nothing to draw on. The turn reads the store back into the badge when
    # it settles, and by then the round it shows is this one.
    return HookResult.block(_goal_block_reason(charged))


def _turn_id(payload: dict[str, object]) -> str:
    """The payload's turn id, or "" when it carries none.

    The payload is not trusted: a missing or non-string id leaves the goal's
    ownership alone rather than binding it to whatever sat in the slot.
    """
    value = payload.get("turn_id")
    return value if isinstance(value, str) else ""


def _is_goal_only_turn(payload: dict[str, object]) -> bool:
    """Whether the turn's whole work was the contract itself.

    `CreateGoal` alone is a turn that answered "what will you do", not one that
    started doing it. A turn that both wrote the goal and called anything else
    is work in progress and is held as before.
    """
    names = _turn_tool_names(payload.get("turn"))
    return bool(names) and names <= GOAL_TOOL_NAMES


def _turn_tool_names(turn: object) -> set[str]:
    """The names of the tools the turn called."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelResponse, ToolCallPart

    if not isinstance(turn, (list, tuple)):
        return set()
    names: set[str] = set()
    for message in turn:
        if not isinstance(message, ModelResponse):
            continue
        for part in getattr(message, "parts", []):
            if isinstance(part, ToolCallPart):
                name = getattr(part, "tool_name", "")
                if isinstance(name, str) and name:
                    names.add(name)
    return names


def _goal_block_reason(goal: Goal) -> str:
    """What the next round is told: the contract, the budget, and the way out.

    The contract's words are model-authored, so they are rendered as text: a
    line break or a delimiter in them must not become another instruction.
    """
    remaining = goal["max_rounds"] - goal["rounds_used"]
    return (
        "[SYSTEM GOAL] This turn is held to a goal that is still open: "
        f"{goal_text_line(goal['objective'])}\n"
        f"Done when: {goal_text_line(goal['done_when'])}\n"
        f"Continue the work; {remaining} of {goal['max_rounds']} rounds remain. "
        "Call UpdateGoal with status `complete` when done_when is met, or "
        "`blocked` with the reason it cannot be — do not answer as if the goal "
        "were finished while it is open."
    )


def _shaped_report(result: HookResult) -> str:
    """The judge's answer as the one line `_verdict` reads.

    A shaped answer is not prose, so it is written back as the line a text
    answer would have been — the verdict, then the detail behind it. Everything
    downstream reads one shape: `_verdict`, the block reason, and the tests.
    """
    shape = result.modifications
    verdict = shape.get("verdict") if isinstance(shape, dict) else None
    if not isinstance(verdict, str) or not verdict:
        return result.output or ""
    detail = shape.get("detail")
    detail_text = detail.strip() if isinstance(detail, str) else ""
    return f"{verdict} — {detail_text}" if detail_text else verdict


def create_finish_nudge_hook_config(
    fork: "RequestSnapshot | None" = None,
) -> AgentHookConfig:
    """The judge's config: read-only tools, an auto-approved run, a shaped word.

    Given the turn's last request, the judge continues it (ADR-0155): it reads
    the conversation from the provider's cache, under the turn's own tool list,
    and answers its word in text, because an output tool would change that list.
    """
    return AgentHookConfig(
        system_prompt=get_prompt("finish_nudge_fork" if fork else "finish_nudge"),
        tools=_JUDGE_TOOLS,
        # The name is how a deployment reaches this judge's own model and
        # thinking keys (`LLM_HOOK_FINISH_NUDGE_MODEL`, `..._THINKING`); the
        # model below is what they fall back to.
        name=_NAME,
        model=CFG.LLM_FINISH_NUDGE_MODEL or None,
        # A hook has no approval channel: a deferred `Read` would judge
        # nothing. Its tool list is fixed to three read-only tools above.
        auto_approve=True,
        # The code an answer makes a claim about, and nothing else: the roots
        # its turn could write, so a `Read` that checks the claim lands and a
        # read of the machine behind it does not.
        read_paths=resolved_writable_roots(get_effective_sandbox_policy()),
        # The verdict is one of three words, so it arrives as one: a reply that
        # does not fit the shape is asked for again rather than read as prose
        # nothing can parse. A fork reads it off the reply's closing line.
        output_type=None if fork else FinishVerdict,
        fork=fork,
    )


async def _judge(context: HookContext, payload: dict[str, object]) -> str | None:
    """The judge's report, or None when it did not run (never blocks)."""
    builder = get_agent_hook_builder()
    if builder is None:
        CFG.LOGGER.warning(
            "Finish-nudge skipped: zrb.llm.engine.agent was never imported in this process."
        )
        return None
    fork = _turn_request_to_fork(payload)
    request = _create_fork_request(payload) if fork else _create_request(payload)
    if not request:
        return None
    judge = builder(create_finish_nudge_hook_config(fork), _NAME)
    deadline = time.monotonic() + CFG.LLM_FINISH_NUDGE_TIMEOUT
    try:
        result = await asyncio.wait_for(
            judge(dataclasses.replace(context, event_data=request)),
            timeout=max(deadline - time.monotonic(), 0),
        )
    except asyncio.TimeoutError:
        CFG.LOGGER.warning(
            "Finish-nudge timed out after %ss, not blocking.",
            CFG.LLM_FINISH_NUDGE_TIMEOUT,
        )
        return None
    if not result.success:
        CFG.LOGGER.warning(f"Finish-nudge failed, not blocking: {result.output}")
        return None
    return _shaped_report(result)


def _turn_request_to_fork(payload: dict[str, object]) -> "RequestSnapshot | None":
    """The turn's last request when the judge can continue it, else None.

    A judge on another model reads a transcript as before: a cache belongs to
    one model, and a different model is the deployment's way of buying a judge
    with other blind spots.
    """
    if not CFG.LLM_FINISH_NUDGE_FORK:
        return None
    # lazy: heavy third-party — the snapshot type loads pydantic-ai, and a Stop
    # with the fork switched off should not pay for it.
    from zrb.llm.contracts.shared.request_fork import (
        RequestSnapshot,
        describe_fork_mismatch,
    )

    snapshot = payload.get("last_request")
    if not isinstance(snapshot, RequestSnapshot):
        return None
    model = resolve_hook_model(_NAME, CFG.LLM_FINISH_NUDGE_MODEL or None)
    mismatch = describe_fork_mismatch(snapshot, model)
    if mismatch is not None:
        CFG.LOGGER.debug(f"Finish-nudge reads a transcript: {mismatch}.")
        return None
    return snapshot


def _final_text(turn: object) -> str:
    """The turn's last assistant answer, or "" when it has none.

    Includes both text parts and a stored `final_result` call so preamble prose
    beside an output call never masks the structured answer itself.
    """
    from zrb.llm.contracts.util.spoken_reply import (  # lazy: zrb internal (heavy via transitive)
        OUTPUT_TOOL_NAME,
        describe_output_call,
    )
    from zrb.llm.engine.agent.types import (  # lazy: zrb internal (heavy via transitive)
        ModelResponse,
        TextPart,
        ToolCallPart,
    )

    if not isinstance(turn, (list, tuple)):
        return ""
    for message in reversed(turn):
        if not isinstance(message, ModelResponse):
            continue
        texts: list[str] = []
        for part in getattr(message, "parts", []):
            if isinstance(part, TextPart) and isinstance(part.content, str):
                texts.append(part.content)
            elif (
                isinstance(part, ToolCallPart)
                and getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME
            ):
                texts.append(describe_output_call(part.args, OUTPUT_TOOL_NAME))
        return "\n".join(texts).strip()
    return ""


# A user-prompt part the system wrote: zrb's own `[SYSTEM ...]` markers, and the
# sensing plugins' `[nudge 12:00, not typed by the user]`.
_SYSTEM_NOTE_RE = re.compile(
    r"\s*(?:\[SYSTEM[\] ]|\[[^\]\n]*not typed by the user[^\]\n]*\])"
)


def _last_request_texts(turn: object) -> tuple[list[str], list[str]]:
    """The last request's text parts as ``(typed, system_notes)``.

    A nudge can arrive in the same request as what the user typed. Joined, the
    two read as one ask, and the judge held the answer to the nudge's errand
    when the user had said something else.
    """
    from zrb.llm.engine.agent.types import (  # lazy: zrb internal (heavy via transitive)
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


def _last_user_text(turn: object) -> str:
    """What the user asked in this turn, or ""; a turn with only system notes
    takes them as the ask, since the system's errand is then the whole job."""
    typed, notes = _last_request_texts(turn)
    return "\n".join(typed or notes).strip()


def _system_notes_beside_user_text(turn: object) -> str:
    """The system notes that arrived with words the user typed, else ""."""
    typed, notes = _last_request_texts(turn)
    return "\n".join(notes).strip() if typed else ""


def _create_request(payload: dict[str, object]) -> str:
    """What the judge reads: the job, the answer, and what the turn did."""
    turn = payload.get("turn")
    asked = _last_user_text(turn)
    if not asked:
        return ""
    answer = _final_text(turn) or str(payload.get("output") or "")
    calls = _tool_digest(turn)
    digest = "\n".join(calls) if calls else "No tool was called this turn."
    changed = _changed_paths(payload.get("changed_paths"))
    return (
        f"The user asked:\n\n{asked}\n\n"
        f"{_notes_and_goal(payload)}"
        f"The assistant's final answer:\n\n{answer}\n\n"
        f"What the turn did ({len(calls)} tool calls):\n\n{digest}\n\n"
        f"Files written through the file tools: {changed or 'none'}"
    )


def _create_fork_request(payload: dict[str, object]) -> str:
    """What a forked judge reads below the turn: where the job starts, and what
    the conversation does not show.

    The answer and the tool calls are already above it, whole, so they are not
    repeated. The job is: a long conversation holds many asks, and the judge
    must know which one the turn was answering.
    """
    asked = _last_user_text(payload.get("turn"))
    if not asked:
        return ""
    changed = _changed_paths(payload.get("changed_paths"))
    return (
        f"The turn to judge began with this message:\n\n{asked}\n\n"
        f"{_notes_and_goal(payload)}"
        f"Files written through the file tools: {changed or 'none'}"
    )


def _notes_and_goal(payload: dict[str, object]) -> str:
    """The system notes beside the ask and the goal the turn is held to, as
    sections ending in a blank line, or "" when there are neither."""
    goal = _open_goal_for_judge(payload)
    goal_section = f"The goal this turn is held to:\n\n{goal}\n\n" if goal else ""
    notes = _system_notes_beside_user_text(payload.get("turn"))
    notes_section = (
        "A system note arrived in the same message. The user did not write it, "
        "and the job is what the user asked, not the note's errand:\n\n"
        f"{notes}\n\n"
        if notes
        else ""
    )
    return f"{notes_section}{goal_section}"


def _open_goal_for_judge(payload: dict[str, object]) -> str:
    """The goal the verdict compares against, or "" when it is not this turn's.

    A goal from another turn is a contract the user has moved past, and showing
    it here is how a stale objective turns an unrelated answer into "unfinished".
    The same rule as the gate above, for the same reason.

    The turn that closes its goal is judged too, against the contract it closed:
    once the goal is complete the store no longer calls it open, and a verdict
    asked without it can only take the answer's word for what was promised.
    """
    goal = goal_manager.get_open_goal(get_current_tool_session())
    if goal is None:
        goal = _goal_this_turn_closed(payload)
    if goal is None:
        return ""
    turn_id = _turn_id(payload)
    if goal["turn_id"] and turn_id and goal["turn_id"] != turn_id:
        return ""
    if _is_goal_only_turn(payload):
        return ""
    return (
        f"- Objective: {goal_text_line(goal['objective'])}\n"
        f"- Done when: {goal_text_line(goal['done_when'])}"
    )


def _goal_this_turn_closed(payload: dict[str, object]) -> Goal | None:
    """The session's goal when this turn was the one that moved it.

    `UpdateGoal` is the only way a goal stops being open, but the call alone is
    not proof of it: a call is refused when the goal was already closed by
    another turn, when the store cannot be written, or when `blocked` arrives
    without a reason. The proof is the status the call asked for, a return that
    is that status's success line rather than a refusal, and a store that now
    holds it. A turn that never moved the goal gets nothing here, which is what
    keeps a contract someone else finished from judging this answer.
    """
    closed = _goal_status_this_turn_closed(payload.get("turn"))
    if closed is None:
        return None
    goal = goal_manager.get_goal(get_current_tool_session())
    if goal is None or goal.get("status") != closed:
        return None
    return goal


# The two statuses that take a goal out of the hands of the round loop. `resume`
# is deliberately absent: it reopens a contract rather than closing one.
_CLOSING_STATUSES = ("complete", "blocked")


def _goal_status_this_turn_closed(turn: object) -> str | None:
    """The status a successful `UpdateGoal` call in this turn moved the goal to.

    Read structurally: the call's `status` argument, paired with the
    `ToolReturnPart` that answers it. A refused call answers with a sentence —
    it already was complete, it could not be written — and that sentence is the
    one thing separating "this turn closed the contract" from "this turn found
    it closed".
    """
    if not isinstance(turn, (list, tuple)):
        return None
    for call_id, status in _update_goal_statuses(turn).items():
        answer = _answer_to(turn, call_id)
        if answer is not None and _is_goal_close_accepted(answer, status):
            return status
    return None


def _update_goal_statuses(turn: list | tuple) -> dict[str, str]:
    """Call id to the closing status an `UpdateGoal` call in the turn asked for.

    `resume` is not collected: it reopens a contract rather than closing one.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelResponse, ToolCallPart

    asked: dict[str, str] = {}
    for message in turn:
        if not isinstance(message, ModelResponse):
            continue
        for part in getattr(message, "parts", []):
            if not isinstance(part, ToolCallPart):
                continue
            if getattr(part, "tool_name", "") != "UpdateGoal":
                continue
            status = _call_status(part)
            if status in _CLOSING_STATUSES:
                asked[part.tool_call_id or ""] = status
    return asked


def _answer_to(turn: list | tuple, call_id: str) -> object | None:
    """The `ToolReturnPart` answering ``call_id``, or ``None``."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelRequest, ToolReturnPart

    for message in turn:
        if not isinstance(message, ModelRequest):
            continue
        for part in getattr(message, "parts", []):
            if not isinstance(part, ToolReturnPart):
                continue
            if (part.tool_call_id or "") == call_id:
                return part
    return None


def _call_status(part: "ToolCallPart") -> str:
    """The `status` argument of an `UpdateGoal` call, or "" when unreadable."""
    try:
        args = part.args_as_dict()
    except (ValueError, AttributeError):
        return ""
    status = args.get("status")
    return status if isinstance(status, str) else ""


def _is_goal_close_accepted(part: object, status: str) -> bool:
    """Whether an `UpdateGoal` return is the success line for ``status``.

    `update_goal` writes `[<session>] Goal complete: …` and `Goal blocked: …` on
    success, and a sentence on every refusal, so the line the store wrote is the
    evidence that the store took the status — not the status the call asked for.
    """
    if str(getattr(part, "outcome", "")).lower() in ("failed", "failure"):
        return False
    expected = "Goal blocked: " if status == "blocked" else "Goal complete: "
    return expected in str(getattr(part, "content", ""))


def _changed_paths(paths: object) -> str:
    """The payload's written paths as one line; the payload is not trusted."""
    if not isinstance(paths, (list, tuple)):
        return ""
    return ", ".join(path for path in paths if isinstance(path, str))


def _tool_digest(turn: object) -> list[str]:
    """One line per tool call in the turn, with its return when there is one."""
    from zrb.llm.engine.agent.types import (  # lazy: zrb internal (heavy via transitive)
        ModelRequest,
        ModelResponse,
        ToolCallPart,
        ToolReturnPart,
    )

    if not isinstance(turn, (list, tuple)):
        return []
    lines: list[str] = []
    positions: dict[str, int] = {}
    for message in turn:
        if isinstance(message, ModelResponse):
            for part in getattr(message, "parts", []):
                if isinstance(part, ToolCallPart):
                    positions[part.tool_call_id or ""] = len(lines)
                    lines.append(f"- {part.tool_name}({_args_hint(part)})")
        elif isinstance(message, ModelRequest):
            for part in getattr(message, "parts", []):
                if not isinstance(part, ToolReturnPart):
                    continue
                position = positions.get(part.tool_call_id or "")
                if position is not None:
                    lines[position] += f" -> {_return_hint(part)}"
    return lines


def _args_hint(part: "ToolCallPart") -> str:
    """The first few arguments of a call, short enough for one line."""
    try:
        args = part.args_as_dict()
    except (ValueError, AttributeError):
        return "?"
    return ", ".join(
        f"{name}={_short(value)}" for name, value in list(args.items())[:3]
    )


def _return_hint(part: object) -> str:
    """What a call returned: its first line, marked when it failed."""
    failed = str(getattr(part, "outcome", "")).lower() in ("failed", "failure")
    text = _short(getattr(part, "content", ""), 120)
    return f"error: {text}" if failed else text


def _short(value: object, limit: int = 60) -> str:
    """*value* on one line, cut to *limit* characters."""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


#: A label a judge puts in front of its verdict. The prompt asks for the word
#: alone and judges write `Verdict: unfinished` anyway; that is the same answer,
#: and reading it as unreadable is a pass the judge did not decide. The emphasis
#: around the label is optional because a model marks the label, not the word:
#: `**Verdict:**` and `**Verdict**:` are the same label.
_VERDICT_LABEL_RE = re.compile(
    r"(?i)^(?:final\s+)?[*_`]*\s*(?:verdict|answer|judgement|judgment)\s*[*_`]*\s*"
    r"[:.—–-]\s*[*_`]*\s*"
)


def _verdict_line(line: str) -> str:
    """*line* without its emphasis, or a `Verdict:`-style label in front."""
    stripped = line.strip().strip("*_`#> ").strip()
    return _VERDICT_LABEL_RE.sub("", stripped, count=1).strip("*_`#> ").strip()


def _verdict(report: str | None) -> tuple[str, str]:
    """`(verdict, detail)` from the judge's closing line.

    An unreadable reply is `("", "")`, which never blocks: a judge that cannot
    say the word has not judged."""
    if not report:
        return "", ""
    for line in reversed(str(report).strip().splitlines()):
        stripped = _verdict_line(line)
        lowered = stripped.lower()
        for verdict in _VERDICTS:
            if lowered.startswith(verdict):
                detail = stripped[len(verdict) :].lstrip(" :—-*_`").strip()
                return verdict, detail
    return "", ""
