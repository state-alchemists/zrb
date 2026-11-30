"""The built-in finish-nudge gate: a synchronous Stop hook, on by default.

It asks the question an author is the worst judge of: did this turn finish the
job? A fresh-context judge reads what the user asked, the answer given, and a
digest of what the turn actually did, then answers `done`, `unfinished` or
`not-mine`. `unfinished` blocks the Stop once, naming the missing step.

Before the judge runs, a model-free check catches the same failure in its
cheapest form: a reply whose final sentence promises an action the turn then
does not take. It costs nothing, it needs no judge, and it fires on the one
failure the prompt has been observed not to prevent.
"""

import asyncio
import dataclasses
import re
import time
from collections import OrderedDict
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.agent_hook_registry import get_agent_hook_builder
from zrb.llm.capabilities.hook.contracts.interface import (
    HookCallable,
    HookContext,
    HookResult,
)
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.contracts.shared.prompt_text import get_prompt

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.engine.agent.types import ToolCallPart

_NAME = "finish-nudge"
#: Slack for the executor's own timeout past the hook's deadline.
_EXECUTOR_GRACE_SECONDS = 30
#: The judge may read the code an answer makes a claim about, and nothing more.
_JUDGE_TOOLS = ["Read", "Grep", "Glob"]
_BLOCK_PREFIX = (
    "[FINISH-NUDGE] The job you were given is not finished. Take the step named "
    "below, then give your complete final answer again — it replaces the "
    "previous one."
)
_VERDICTS = ("done", "unfinished", "not-mine")
#: A closing sentence that promises work. Only the final sentence counts: a reply
#: that opens "Let me check" and then checks is answering, while one that ends
#: "I'll run the tests now" and stops has left the work undone.
_PROMISE_RE = re.compile(
    r"\b(i'll|i will|i am going to|i'm going to|i am about to|i'm about to|"
    r"let me|next,? i|now i)\b",
    re.IGNORECASE,
)
#: Promises whose keeping is the user's, so the turn really is finished.
_NOT_A_PROMISE = (
    "let me know",
    "i'll leave",
    "i will leave",
    "i'll wait",
    "i will wait",
)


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
    """Nudge the turn in *payload* for its promise or its verdict, else pass."""
    promise = promised_action(payload.get("turn"))
    if promise:
        return HookResult.block(f"{_BLOCK_PREFIX}\n\n{promise}")
    report = await _judge(context, payload)
    verdict, detail = _verdict(report)
    if verdict != "unfinished":
        # A pass is silent: this hook runs on every Stop, and a result carrying
        # "nothing to report" is what every other reader of the list has to
        # learn to ignore.
        return HookResult()
    return HookResult.block(f"{_BLOCK_PREFIX}\n\n{detail or report}")


async def _judge(context: HookContext, payload: dict[str, object]) -> str | None:
    """The judge's report, or None when it did not run (never blocks)."""
    builder = get_agent_hook_builder()
    if builder is None:
        CFG.LOGGER.warning(
            "Finish-nudge skipped: zrb.llm.engine.agent was never imported in this process."
        )
        return None
    request = _create_request(payload)
    if not request:
        return None
    judge = builder(
        AgentHookConfig(
            system_prompt=get_prompt("finish_nudge"),
            tools=_JUDGE_TOOLS,
            model=CFG.LLM_FINISH_NUDGE_MODEL or None,
            # A hook has no approval channel: a deferred `Read` would judge
            # nothing. Its tool list is fixed to three read-only tools above.
            auto_approve=True,
        )
    )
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
    return result.output


def promised_action(turn: object) -> str | None:
    """The promise this turn closed on and then did not keep, or None.

    Free of any model call, so it survives a judge that is switched off, out of
    time or failing."""
    if _has_call_after_final_text(turn):
        return None
    closing = _closing_sentence(_final_text(turn))
    if not closing or not _PROMISE_RE.search(closing):
        return None
    if any(phrase in closing.lower() for phrase in _NOT_A_PROMISE):
        return None
    return closing


def _has_call_after_final_text(turn: object) -> bool:
    """Whether a tool call follows the turn's last assistant text.

    A promise the turn then acted on is being kept, not abandoned — what is
    still missing is the report, and that is the judge's question, not this
    check's."""
    from zrb.llm.engine.agent.types import (  # lazy: zrb internal (heavy via transitive)
        ModelResponse,
        TextPart,
        ToolCallPart,
    )

    if not isinstance(turn, (list, tuple)):
        return False
    last_text = -1
    last_call = -1
    for index, message in enumerate(turn):
        if not isinstance(message, ModelResponse):
            continue
        for part in getattr(message, "parts", []):
            if isinstance(part, ToolCallPart):
                last_call = index
            elif isinstance(part, TextPart) and isinstance(part.content, str):
                last_text = index
    return last_call >= 0 and last_call >= last_text


def _closing_sentence(text: str) -> str:
    """The last sentence of *text*, or "" when it closes on a fence or a table.

    A diff, a table or a heading ends a reply as often as a sentence does, and
    none of them is a promise."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    last = lines[-1]
    if last.startswith(("```", "|", "#")):
        return ""
    return last.rsplit(". ", 1)[-1].strip()


def _final_text(turn: object) -> str:
    """The turn's last assistant text, or "" when it has none."""
    from zrb.llm.engine.agent.types import (  # lazy: zrb internal (heavy via transitive)
        ModelResponse,
        TextPart,
    )

    if not isinstance(turn, (list, tuple)):
        return ""
    for message in reversed(turn):
        if not isinstance(message, ModelResponse):
            continue
        texts = [
            part.content
            for part in getattr(message, "parts", [])
            if isinstance(part, TextPart) and isinstance(part.content, str)
        ]
        return "\n".join(texts).strip()
    return ""


def _last_user_text(turn: object) -> str:
    """The last thing the user said in this turn, or ""."""
    from zrb.llm.engine.agent.types import (  # lazy: zrb internal (heavy via transitive)
        ModelRequest,
        UserPromptPart,
    )

    if not isinstance(turn, (list, tuple)):
        return ""
    for message in reversed(turn):
        if not isinstance(message, ModelRequest):
            continue
        texts = [
            part.content
            for part in getattr(message, "parts", [])
            if isinstance(part, UserPromptPart) and isinstance(part.content, str)
        ]
        if texts:
            return "\n".join(texts).strip()
    return ""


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
        f"The assistant's final answer:\n\n{answer}\n\n"
        f"What the turn did ({len(calls)} tool calls):\n\n{digest}\n\n"
        f"Files written through the file tools: {changed or 'none'}"
    )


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


def _verdict(report: str | None) -> tuple[str, str]:
    """`(verdict, detail)` from the judge's closing line.

    An unreadable reply is `("", "")`, which never blocks: a judge that cannot
    say the word has not judged."""
    if not report:
        return "", ""
    for line in reversed(str(report).strip().splitlines()):
        stripped = line.strip().strip("*_`#> ").strip()
        lowered = stripped.lower()
        for verdict in _VERDICTS:
            if lowered.startswith(verdict):
                detail = stripped[len(verdict) :].lstrip(" :—-").strip()
                return verdict, detail
    return "", ""
