"""The built-in finish-nudge gate: a synchronous Stop hook, on by default.

It asks one question: did this turn finish the job? The judge continues the
turn's last request on the turn's own model, so it reads the conversation from
the provider's cache with every tool result whole, is told which message began
the turn, and answers `done`, `unfinished` or `not-mine`. `unfinished` blocks
the Stop once, naming the missing step.

The judgement is the judge's alone: a regex reads English only and matches only
the shapes someone listed, while one judge reading the turn costs more and
answers in the turn's own language. Before it, `finish_nudge_checks` reads what
the turn's record settles without a model (an unread background command, an open
todo, a claim of verification with no tool call behind it) and names that gap
itself.
"""

import asyncio
import dataclasses
import time
from collections import OrderedDict
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.agent_hook_registry import get_agent_hook_builder
from zrb.llm.capabilities.hook.builtin.finish_nudge_checks import find_turn_gaps
from zrb.llm.capabilities.hook.builtin.finish_nudge_goal import block_for_open_goal
from zrb.llm.capabilities.hook.builtin.finish_nudge_request import (
    count_typed_messages,
    create_judge_request,
)
from zrb.llm.capabilities.hook.builtin.finish_nudge_verdict import read_verdict
from zrb.llm.capabilities.hook.contracts.interface import (
    HookCallable,
    HookContext,
    HookResult,
)
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.sandbox.policy import resolved_workspace_roots
from zrb.llm.capabilities.sandbox.state import get_effective_sandbox_policy
from zrb.llm.contracts.shared.in_flight_work import has_in_flight_work
from zrb.llm.contracts.shared.prompt_text import get_prompt

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot

_NAME = "finish-nudge"
#: Slack for the executor's own timeout past the hook's deadline.
_EXECUTOR_GRACE_SECONDS = 30
#: The judge may read the code an answer makes a claim about, and nothing more.
_JUDGE_TOOLS = ["Read", "Grep", "Glob"]
# Arrives as the turn's next user prompt, so the text says whose voice it is:
# read as the user's, it drew "You're right, ..." and a repeat of the answer.
# It fires on Stop, after the reply reached the user, so it asks for the delta --
# never a second copy of that reply, which was spoken twice.
_BLOCK_PREFIX = (
    "[SYSTEM FINISH-NUDGE] The system wrote this, not the user, so do not answer "
    "or thank it. Your reply already reached them; do not write it again. One "
    "thing below was left undone. Settle it the way it asks, with a tool call "
    "where that settles it, and then stop. Speak to them again only if what they "
    "were told was wrong or incomplete, and then one short correction naming "
    "what changed -- never a second version of the answer."
)
# Used when no live answer presenter has shown the first reply yet (non-streaming
# or headless callers): a correction-only fragment would otherwise replace the
# unseen reply, while an empty stop preserves the original reply automatically.
_UNPRESENTED_BLOCK_PREFIX = (
    "[SYSTEM FINISH-NUDGE] The system wrote this, not the user, so do not answer "
    "or thank it. One thing below was left undone. Settle it the way it asks, "
    "with a tool call where that settles it. Your earlier reply has not been "
    "shown to the user yet: if nothing in it needs to change, stop with no "
    "further text and your earlier reply will be returned; if anything changed, "
    "write the complete updated answer."
)


def _block_prefix(payload: dict[str, object]) -> str:
    """Delta-only prefix when the reply already reached the screen, else full."""
    if payload.get("answer_presented", True):
        return _BLOCK_PREFIX
    return _UNPRESENTED_BLOCK_PREFIX


def register_finish_nudge_hook(manager: "HookManager") -> None:
    """Hook factory: register the gate on *manager* when it is switched on."""
    if not CFG.LLM_FINISH_NUDGE_ENABLED:
        return
    if _NAME in manager.registry.get_configs():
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
    manager.registry.record_config(_NAME, config)
    manager.add_hook(create_finish_nudge_hook(), [HookEvent.STOP], config)


def create_finish_nudge_hook() -> HookCallable:
    """The gate. Blocks a given turn at most once per reader, keyed by `turn_id`.

    The judge blocks a turn once, and the free checks (`finish_nudge_checks`)
    block it once, in their own record: a turn holds at most two nudges, one
    from each, so neither can loop. A message the user sends mid-turn opens
    both again (`_read_budget_key`): it is a new ask the earlier nudges never
    saw. Each record keeps its entries past a turn
    that ends mid-continuation, so at most `CFG.LLM_FINISH_NUDGE_MAX_TRACKED_TURNS`
    are held, oldest dropped first. A second block could only report what the
    first one did, and a judge that must insist twice has already lost.
    Sub-agent runs are skipped: the parent turn is what the user asked.
    """
    nudged: OrderedDict[str, None] = OrderedDict()
    checked: OrderedDict[str, None] = OrderedDict()

    async def finish_nudge(context: HookContext) -> HookResult:
        payload = context.event_data if isinstance(context.event_data, dict) else {}
        if payload.get("nested_run"):
            return HookResult()
        # Waiting is not unfinished: in-flight work opens the next turn by itself,
        # and asking the goal first would resume this turn against the very work
        # it is waiting on.
        if _is_work_in_flight(payload):
            return HookResult()
        # The goal answers before `nudged` is consulted and is never recorded in
        # it: its rounds are its own budget, and once-per-turn is the judge's rule.
        goal_block = block_for_open_goal(payload)
        if goal_block is not None:
            return goal_block
        turn = _read_budget_key(payload)
        # Free before paid: a gap the record shows needs no judge to name it. The
        # judge still runs on the answer that follows.
        if turn not in checked:
            gaps = find_turn_gaps(payload)
            if gaps:
                _record_nudged_turn(checked, turn)
                return HookResult.block(
                    f"{_block_prefix(payload)}\n\n" + "\n".join(gaps)
                )
        if turn and turn in nudged:
            return HookResult()
        result = await _nudge(context, payload)
        if result.modifications.get("decision") == "block":
            _record_nudged_turn(nudged, turn)
        return result

    return finish_nudge


def create_finish_nudge_hook_config(fork: "RequestSnapshot") -> AgentHookConfig:
    """The judge's config: read-only tools, an auto-approved run, the turn forked.

    The judge continues the turn's last request: it reads the conversation from
    the provider's cache, under the turn's own tool list and model, and answers
    its word in text, because an output tool would change that list.
    """
    return AgentHookConfig(
        system_prompt=get_prompt("finish_nudge"),
        tools=_JUDGE_TOOLS,
        name=_NAME,
        # A hook has no approval channel: a deferred `Read` would judge
        # nothing. Its tool list is fixed to three read-only tools above.
        auto_approve=True,
        # The code an answer makes a claim about, and nothing else: the workspace
        # roots its turn could touch (no package caches), so a `Read` that checks
        # the claim lands and a read of the machine behind it does not.
        read_paths=resolved_workspace_roots(get_effective_sandbox_policy()),
        fork=fork,
    )


def _read_budget_key(payload: dict[str, object]) -> str:
    """The key the once-per-turn budgets are kept under.

    The turn, and how many messages the user has typed into it. A message sent
    mid-turn joins the running turn, so a turn keyed alone spent its nudges
    on the first job and passed whatever the user asked after it unchecked.
    """
    turn = str(payload.get("turn_id") or payload.get("run_scope") or "")
    if not turn:
        return ""
    return f"{turn}#{count_typed_messages(payload.get('turn'))}"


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
    return has_in_flight_work()


def _record_nudged_turn(nudged: "OrderedDict[str, None]", turn: str) -> None:
    """Remember *turn* as nudged, dropping the oldest entries past the cap."""
    nudged[turn] = None
    while len(nudged) > max(CFG.LLM_FINISH_NUDGE_MAX_TRACKED_TURNS, 1):
        nudged.popitem(last=False)


async def _nudge(context: HookContext, payload: dict[str, object]) -> HookResult:
    """Nudge the turn in *payload* for the judge's verdict, else pass."""
    report = await _run_judge(context, payload)
    verdict, detail = read_verdict(report)
    if verdict != "unfinished":
        # A pass is silent: this hook runs on every Stop, and a result carrying
        # "nothing to report" is what every other reader of the list has to
        # learn to ignore.
        return HookResult()
    return HookResult.block(f"{_block_prefix(payload)}\n\n{detail or report}")


async def _run_judge(context: HookContext, payload: dict[str, object]) -> str | None:
    """The judge's report, or None when it did not run (never blocks)."""
    builder = get_agent_hook_builder()
    if builder is None:
        CFG.LOGGER.warning(
            "Finish-nudge skipped: zrb.llm.engine.agent was never imported in this process."
        )
        return None
    fork = _get_turn_request_snapshot(payload)
    request = create_judge_request(payload)
    if fork is None or not request:
        return None
    judge = builder(create_finish_nudge_hook_config(fork), _NAME)
    return await _await_judge(judge, dataclasses.replace(context, event_data=request))


async def _await_judge(judge: HookCallable, context: HookContext) -> str | None:
    """The judge's output within the configured deadline, or None on a miss."""
    deadline = time.monotonic() + CFG.LLM_FINISH_NUDGE_TIMEOUT
    try:
        result = await asyncio.wait_for(
            judge(context), timeout=max(deadline - time.monotonic(), 0)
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
    return result.output or ""


def _get_turn_request_snapshot(
    payload: dict[str, object],
) -> "RequestSnapshot | None":
    """The turn's last request, or None when the turn recorded none.

    A turn that sent no request has no conversation to judge, so the gate
    passes it.
    """
    # lazy: heavy third-party — the snapshot type loads pydantic-ai.
    from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot

    snapshot = payload.get("last_request")
    if not isinstance(snapshot, RequestSnapshot):
        CFG.LOGGER.debug("Finish-nudge skipped: the turn recorded no request.")
        return None
    return snapshot
