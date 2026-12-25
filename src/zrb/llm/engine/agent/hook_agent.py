"""Builds the `HookType.AGENT` hook callable — the one hook type implemented
as a real sub-agent turn, so it's the one hook builder that lives in the
agent package rather than in `hook/creator.py` (which builds command and
prompt hooks, neither of which needs the agent-building subsystem).

Registers itself into `hook.agent_hook_registry` as an import side effect
(see the bottom of this file and `agent/__init__.py`), so `hook/manager.py`
never has to import this module directly.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any, TypeVar, cast

from zrb.config.config import CFG
from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.hook.agent_hook_registry import register_agent_hook_builder
from zrb.llm.capabilities.hook.contracts.interface import (
    HookCallable,
    HookContext,
    HookResult,
)
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.hook_setting import (
    read_hook_setting,
    resolve_hook_model,
    resolve_hook_thinking,
)
from zrb.llm.contracts.shared.delegation_api import registered_sub_agent_manager
from zrb.llm.contracts.shared.tool_registry import tool_registry
from zrb.llm.contracts.shared.tool_resolver import (
    resolve_tools_by_name,
    resolved_tool_name,
)
from zrb.llm.contracts.util.history_formatter import TranscriptPolicy
from zrb.llm.engine.agent.common import wrap_tool

# Importing the seed is what gives `tool_registry` the built-in tools, which is
# the surface a hook resolves against — and the reason this module can answer
# "what is `Read`?" without a sub-agent manager.
from zrb.llm.engine.agent.tool_seed import seed_default_tools  # noqa: F401


def create_agent_hook(config: AgentHookConfig, name: str = "") -> HookCallable:
    async def agent_hook(context: HookContext) -> HookResult:
        """Run an agent with the configured system prompt over the event payload."""
        # lazy: zrb internal (heavy via transitive). Not itself circular, but
        # with hook/manager.py's matching deferral it keeps hook.creator out
        # of zrb.llm.engine.agent's eager import closure.
        from zrb.llm.capabilities.hook.execution.creator import run_llm_hook

        resolved_tools = resolve_agent_hook_tools(config.tools)
        if config.tools and not resolved_tools:
            # Every named tool is unavailable (usually config-gated off), so
            # the LLM call could do nothing; skip it. A hook that wants zero
            # tools leaves `tools` empty and never reaches here.
            return HookResult(
                success=True,
                output=(
                    "Skipped: none of this hook's configured tools "
                    f"({', '.join(config.tools)}) are currently available."
                ),
            )
        return await run_llm_hook(
            kind="agent",
            # A deployment's key for this hook beats what the hook ships with,
            # because a built-in's own model is computed, not chosen. Unset
            # falls through to `run_llm_hook`'s own fallback, the current run's.
            model=resolve_hook_model(config.name, config.model),
            thinking=resolve_hook_thinking(config.name, config.thinking),
            system_prompt=config.system_prompt,
            user_prompt=_agent_hook_input(context, config),
            tools=resolved_tools,
            auto_approve=config.auto_approve,
            output_type=config.output_type,
            read_paths=config.read_paths,
            hook_name=name,
            fork=config.fork,
        )

    return agent_hook


def resolve_agent_hook_tools(names: list[str]) -> list:
    """Resolve `AgentHookConfig.tools` (names, Claude-compatible aliases
    honored) into real tool callables — including config-gated tools like the
    memory ones, which live behind factories rather than the static registry.

    Two surfaces are merged: what zrb ships to every agent — `tool_registry`,
    which `agent/tool_seed.py` fills — and whatever a host registered on the
    delegation manager, which a hook has always been able to name and which
    wins a collision, as it does for a sub-agent. The manager is asked through
    `shared/delegation_api.py`: an agent may not import the subagent package,
    and a manager nobody loaded cannot be holding a registration.
    """
    if not names:
        return []
    # Mirrors resolve_agent_build's own ctx-less fallback (subagent/building.py)
    # — a hook fires outside any task run, so there is no real ctx to reuse.
    ctx = Context(
        shared_ctx=SharedContext(), task_name="agent-hook", color=0, icon="🪝"
    )
    tools, factories = _hook_tool_surface()
    resolved = resolve_tools_by_name(names, tools, factories, ctx)
    # Unguarded: `create_agent` wraps these tools again and its toolset wrapper
    # holds the one gate and the error containment (a `[SYSTEM SUGGESTION]` error
    # returns as a tool result instead of aborting the hook run).
    return [
        wrap_tool(_optional_purpose(_undeferred(tool)), guarded=False)
        for tool in _first_by_name(resolved)
    ]


_ToolLike = TypeVar("_ToolLike")


def _optional_purpose(tool: _ToolLike) -> _ToolLike:
    """The tool with `purpose` no longer required in the schema a model reads.

    A hook runs with nobody at the desk, so the phrase is narration to an empty
    room: a `Grep` that omits it fails for a sentence no one was going to hear.
    The function is copied rather than edited — the way `_undeferred` copies a
    tool — so the registry's own entry, and the main agent that reads it, keeps
    the requirement. A tool the registry holds as a bare callable is copied as
    it is; one a host registered as a `Tool` keeps its other fields.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.capabilities.tool.purpose import optional_purpose

    function = getattr(tool, "function", None)
    if callable(function):
        relaxed = optional_purpose(function)
        if relaxed is function:
            return tool
        try:
            return cast(
                _ToolLike, dataclasses.replace(cast(Any, tool), function=relaxed)
            )
        except TypeError:
            return tool
    if callable(tool):
        return cast(_ToolLike, optional_purpose(tool))
    return tool


def _hook_tool_surface() -> "tuple[dict[str, Any], list[Any]]":
    """The tools and factories a hook resolves a name against."""
    manager = registered_sub_agent_manager()
    if manager is None:
        return tool_registry.tools_by_name(), list(tool_registry.get_tool_factories())
    return (
        dict(manager.get_tool_registry()),
        [*manager.get_tool_factories(), *tool_registry.get_tool_factories()],
    )


def _first_by_name(tools: list) -> list:
    """One tool per name, the earlier one kept.

    A host may register a factory that produces a tool the shipped set also
    produces; the manager's factories come first, so the host's copy is the one
    that reaches the hook, and the agent never receives two tools with one name.
    """
    seen: set[str] = set()
    kept: list = []
    for tool in tools:
        name = resolved_tool_name(tool)
        if name is not None:
            if name in seen:
                continue
            seen.add(name)
        kept.append(tool)
    return kept


def _undeferred(tool: Any) -> Any:
    """Strip `defer_loading` from *tool* if the shared registry/factories set
    it (e.g. a tool deferred for the main agent's rare use — see
    `agent/tool_seed.py::seed_tool_factories`).

    A hook names its tools explicitly in its own config; there is no big
    catalogue for `defer_loading` to hide a rare tool inside, so all it would
    do here is force an extra search-then-call round trip on every hook run
    that needs the tool, which is most of them.
    """
    if getattr(tool, "defer_loading", False):
        try:
            return dataclasses.replace(tool, defer_loading=False)
        except TypeError:
            return tool
    return tool


def _agent_hook_input(context: HookContext, config: AgentHookConfig) -> str:
    """What to hand the agent as its user turn: the event, then the config's note.

    A `history`/`turn` payload (a list of pydantic-ai `ModelMessage`) is
    rendered through the shared transcript renderer rather than `str()`'d —
    the raw payload is a dict of Python objects, not text a model should read.

    `input_note` follows it because a hook can need the state of a file and not
    only the event. A note that cannot be built leaves the turn as it was: the
    hook's own write is what reports the failure, and a reviewer that never ran
    would be a worse answer than one that ran without the extra paragraph.
    """
    text = _event_text(context, config)
    try:
        note = config.input_note(context).strip() if config.input_note else ""
    except OSError:
        return text
    return f"{text}\n\n{note}" if note else text


# A hook's opening request is read with nothing cached behind it, so its
# transcript is cut by size: tool returns are the larger share, and one `Write`
# or board write carries the whole deliverable in its arguments. The head and
# the arguments are settings — `LLM_HOOK_TOOL_RETURN_HEAD_CHARS`,
# `LLM_HOOK_TOOL_CALL_ARGS_CHARS`, and a per-hook key each — because the
# deployment pays the prompt. The tail is not: a return keeps both ends because
# a head-only cut can invert what it said, so the tail is the shape of the cut
# rather than a budget. It is the head's own width, so the rule is one number a
# reader can hold — and that width is only affordable because a hook handed a
# cut return can re-derive the file it came from through `Read`.
_HOOK_TOOL_RETURN_TAIL_CHARS = 600
# The reviewer writes claims out of what these return, so its own store's
# answers arrive whole: a claim read off a capped return is a claim off a
# fragment, and it goes into memory for every later session to read.
_MEMORY_TOOL_NAMES = frozenset({"SearchMemory", "Remember", "Forget"})
# The assistant's reply is not an instruction but the message itself: it is
# handed over whole, because a reader given the front and the back of a reply
# records the half it read as what was said. Everything else that carries a
# deliverable in its arguments — a `Write`, a board write — stays capped.
_REPLY_TOOL_NAMES = frozenset({"final_result"})
# The two cuts a deployment may move, and the policy field each sets. A hook's
# own key is spelled from its registered name, so `memory-reviewer` reads
# `LLM_HOOK_MEMORY_REVIEWER_TOOL_RETURN_HEAD_CHARS`.
_PER_HOOK_CUTS = (
    ("TOOL_RETURN_HEAD_CHARS", "tool_return_head_chars"),
    ("TOOL_CALL_ARGS_CHARS", "tool_call_args_chars"),
)


def _default_render_policy() -> TranscriptPolicy:
    """The policy a hook renders through when its config names none.

    The two numbers are settings rather than constants: the deployment pays the
    hook's prompt, and it knows its own model's context better than this file
    does. A hook that needs another cut still says so in its own
    `render_policy`, which wins over both its key and this default.
    """
    return TranscriptPolicy(
        tool_return_head_chars=CFG.LLM_HOOK_TOOL_RETURN_HEAD_CHARS,
        tool_return_tail_chars=_HOOK_TOOL_RETURN_TAIL_CHARS,
        tool_return_keep=_MEMORY_TOOL_NAMES,
        include_thinking=False,
        tool_call_args_chars=CFG.LLM_HOOK_TOOL_CALL_ARGS_CHARS,
        tool_call_args_keep=_REPLY_TOOL_NAMES,
    )


def _hook_env_cut(name: str | None) -> dict[str, int]:
    """The cuts named for the hook registered as *name*, if it names any.

    Read through the declared `EnvField`s rather than from `os.environ`, so
    `zrb config explain` covers these keys and the config-docs ratchet fails
    when one is documented nowhere. A hook file's own hook has no declared key:
    it says its cut in the `render_policy` it already had to write.
    """
    cuts: dict[str, int] = {}
    for env_part, field_name in _PER_HOOK_CUTS:
        value = read_hook_setting(name, env_part)
        if isinstance(value, int):
            cuts[field_name] = value
    return cuts


def _resolve_policy(config: AgentHookConfig) -> TranscriptPolicy:
    """What *config* renders through, read in the order the pieces win.

    A hook's own key beats its own `render_policy`: the key is a deployment
    setting and the file is the hook's default, and the deployment is the one
    paying the tokens. Both beat the shared default. Only the key's own field
    moves — a hook naming one cut keeps the rest of its policy as written.
    """
    policy = _named_render_policy(config)
    cuts = _hook_env_cut(config.name)
    if not cuts:
        return policy
    return dataclasses.replace(policy, **cuts)


def _named_render_policy(config: AgentHookConfig) -> TranscriptPolicy:
    """The policy *config* itself names, laid over the default above.

    A hook file's JSON arrives as a mapping, so its fields are read by name and
    only the ones it names move: the standard cut stays underneath them. A
    policy built from the mapping alone would hand the hook the dataclass's
    neutral values for every field it did not name — returns whole, the writer's
    thinking back in, and the assistant's reply cut because the keep list it
    never mentioned went with it — so naming one cut would undo the four the
    default sets. A hook written in code still gets exactly the
    `TranscriptPolicy` it built.

    An unknown name is refused rather than ignored: a policy silently missing
    the field its author typed is a hook reading a transcript its author did not
    ask for, and nothing would announce the mistake.
    """
    # lazy: heavy third-party (transitively imports pydantic_ai)
    from zrb.llm.contracts.util.history_formatter import TranscriptPolicy

    named = config.render_policy
    if isinstance(named, TranscriptPolicy):
        return named
    if not isinstance(named, Mapping):
        return _default_render_policy()
    fields = {field.name for field in dataclasses.fields(TranscriptPolicy)}
    unknown = sorted(set(named) - fields)
    if unknown:
        raise ValueError(
            f"Hook render_policy has no field {', '.join(unknown)}; "
            f"it takes {', '.join(sorted(fields))}."
        )
    values = dict(named)
    for keep_field in ("tool_return_keep", "tool_call_args_keep"):
        if keep_field in values:
            # JSON gives a list; the policy holds a set.
            values[keep_field] = frozenset(cast("list[str]", values[keep_field]))
    # Only the names are validated here. The values are the hook author's to
    # type, and a wrong one fails on the field it was written for.
    return dataclasses.replace(
        _default_render_policy(), **cast("dict[str, Any]", values)
    )


def _event_text(context: HookContext, config: AgentHookConfig) -> str:
    """The event's own payload, as text an agent can read.

    A transcript is rendered whole with one cap on it: tool returns are cut to
    `LLM_HOOK_TOOL_RETURN_HEAD_CHARS` at the top and
    `_HOOK_TOOL_RETURN_TAIL_CHARS` at the bottom with the gap named, and the
    writer's thinking is left out. A hook fires outside the turn loop, so its
    opening request has no cached prefix to read and pays nearly every token of
    its prompt fresh; the returns are where most of those tokens are, and the
    thinking is what a second reader is meant to be free of. Whatever
    `input_note` appends is outside the transcript and is never capped.

    The assistant's reply is the one call handed over whole: its arguments are
    the message, not an instruction, and a reader given the front and the back
    of a reply records the half it read as what was said.

    A config that names its own `render_policy` renders through that instead,
    as a `TranscriptPolicy` or as the mapping a hook file's JSON holds: the
    reviewer that writes memories wants the turn whole, while a hook that reads
    one claim out of it wants the arguments. A hook registered under a name the
    config carries may also be moved by its own key, which wins.
    """
    payload = context.event_data
    if isinstance(payload, dict):
        turns = payload.get("turns")
        messages = payload.get("turn") or payload.get("history")
        if messages:
            # lazy: heavy third-party (transitively imports pydantic_ai)
            from zrb.llm.contracts.util.history_formatter import (
                format_history_as_text,
            )

            policy = _resolve_policy(config)
            if isinstance(turns, list) and len(turns) > 1:
                # A reviewer handed a batch: each turn rendered on its own under a
                # heading, so "the transcript's first message is the person's"
                # holds for every turn rather than only the first.
                return "\n\n".join(
                    f"### Turn {index} of {len(turns)}\n\n"
                    + format_history_as_text(turn, full=True, policy=policy)
                    for index, turn in enumerate(turns, start=1)
                )
            return format_history_as_text(messages, full=True, policy=policy)
    if payload:
        return str(payload)
    if context.prompt:
        return context.prompt
    return f"Hook event: {context.event.value}"


register_agent_hook_builder(create_agent_hook)
