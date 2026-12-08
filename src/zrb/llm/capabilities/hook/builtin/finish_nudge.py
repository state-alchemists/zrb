"""The built-in finish-nudge gate: a synchronous Stop hook, on by default.

It asks the question an author is the worst judge of: did this turn finish the
job? A fresh-context judge reads what the user asked, the answer given, and a
digest of what the turn actually did, then answers `done`, `unfinished` or
`not-mine`. `unfinished` blocks the Stop once, naming the missing step.

The judge is spent only where a claim can be false. A turn that called no tool
answered a question, and a turn that only read and answered cannot have left
work undone, so both pass without a model call; a write, a `Shell` command or a
delegate can leave a step behind and is judged.

The decision is the judge's alone: a regex reads English only and matches only
the shapes someone listed, while one judge reading the turn costs more and
answers in the turn's own language.
"""

import asyncio
import dataclasses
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
from zrb.llm.capabilities.hook.turn_evidence import turn_tool_names
from zrb.llm.contracts.shared.prompt_text import get_prompt

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.engine.agent.types import ToolCallPart

_NAME = "finish-nudge"
#: Slack for the executor's own timeout past the hook's deadline.
_EXECUTOR_GRACE_SECONDS = 30
#: The judge may read the code an answer makes a claim about, and nothing more.
_JUDGE_TOOLS = ["Read", "Grep", "Glob"]
#: Calls that only read or search: a turn made of these left nothing to finish.
#: `LspRenameSymbol` is deliberately absent — it writes.
_PURE_LOOKUP_TOOL_NAMES = frozenset(
    {
        "Read",
        "LS",
        "Glob",
        "Grep",
        "AnalyzeFile",
        "WebSearch",
        "WebFetch",
        "SearchMemory",
        "TodoRead",
        "ActivateSkill",
        "SearchSkill",
        "LspFindDefinition",
        "LspFindReferences",
        "LspGetDiagnostics",
        "LspGetDocumentSymbols",
        "LspGetWorkspaceSymbols",
        "LspGetHoverInfo",
        "LspListServers",
        "ListWorktrees",
    }
)
# Arrives as the turn's next user prompt, so the text says whose voice it is.
_BLOCK_PREFIX = (
    "[SYSTEM FINISH-NUDGE] The job you were given is not finished. Take the step "
    "named below, then give your complete final answer again — it replaces the "
    "previous one."
)
_VERDICTS = ("done", "unfinished", "not-mine")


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


def _should_judge_turn(turn: object) -> bool:
    """Whether *turn* did anything that can be left unfinished.

    A turn with no tool call answered a question, and a turn whose every call
    is a lookup only read and answered: neither can have skipped a step, so
    neither spends the judge. Everything else is judged — a write, a `Shell`
    command, a delegate, `TodoWrite`, a plan-mode tool, and any name the list
    does not know. A `Shell` call matters most: "I ran the tests and they pass"
    is exactly the claim the judge exists to check.

    The measurement behind the rule: on 710 main-agent turns in December, 70
    (9.9%) called no tool and were 1.9% of fresh tokens, and two more only
    looked. The judge is an awaited call with a 16-second median, so those
    informational turns paid for a verdict on a question with nothing to
    finish, and an `unfinished` verdict restarted one. Changing which turns
    are judged means changing `_PURE_LOOKUP_TOOL_NAMES`, not this branch.
    """
    messages = turn if isinstance(turn, (list, tuple)) else ()
    return any(
        name not in _PURE_LOOKUP_TOOL_NAMES for name in turn_tool_names(messages)
    )


async def _nudge(context: HookContext, payload: dict[str, object]) -> HookResult:
    """Nudge the turn in *payload* for the judge's verdict, else pass."""
    if not _should_judge_turn(payload.get("turn")):
        return HookResult()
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
