"""Building the agent, and the wrapper every tool call passes through.

`create_agent` resolves the model, wraps each tool and toolset, and applies the
settings a request needs. `SafeToolsetWrapper.call_tool` is the one chokepoint
where PreToolUse, the gates and PostToolUse fire; driving it is `run/runner.py`'s.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
from collections.abc import Callable
from functools import wraps
from typing import TYPE_CHECKING, Any, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import get_run_hook_manager
from zrb.llm.contracts.config.model_resolver import resolve_configured_model
from zrb.llm.contracts.shared.agent_tool_result import has_multimodal, tool_return
from zrb.llm.contracts.util.capabilities import model_capabilities
from zrb.llm.contracts.util.prompt import expand_prompt
from zrb.llm.engine.agent.gates import permission_gate, sandbox_gate
from zrb.llm.engine.agent.run.error_classifier import add_credential_hint
from zrb.llm.engine.agent.run.hook_result_extractor import (
    extract_post_tool_decision,
    extract_pre_tool_decision,
)
from zrb.llm.engine.agent.spill import maybe_spill
from zrb.llm.engine.agent.truncate import truncate_tool_content
from zrb.util.signature import can_take_positional
from zrb.util.string.conversion import to_string

if TYPE_CHECKING:
    from collections.abc import Awaitable, Sequence

    from pydantic_ai import (
        Agent,
        RunContext,
        Tool,
        ToolReturn,
    )
    from pydantic_ai.capabilities import AbstractCapability
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models import Model
    from pydantic_ai.output import OutputDataT, OutputSpec
    from pydantic_ai.settings import ModelSettings
    from pydantic_ai.tools import ToolFuncEither
    from pydantic_ai.toolsets import AbstractToolset
    from pydantic_ai.toolsets.abstract import ToolsetTool

    # zrb applies history processors itself in runner._prepare_history (passing
    # an extra positional `reserved_tokens` arg), so the contract is broader
    # than pydantic-ai's `HistoryProcessor` type alias. Kept local to avoid
    # depending on a private pydantic-ai symbol.
    HistoryProcessor = Callable[..., Awaitable[list[ModelMessage]]]


def wrap_tool(tool: "Tool | ToolFuncEither") -> "Tool | ToolFuncEither":
    """Wrap a tool with error handling to prevent crashes."""
    # lazy: tests patch zrb.llm.capabilities.permission.tool_capability; hoisting would
    # bind the name at this module's load time and bypass the mock.
    from zrb.llm.capabilities.permission import capability_metadata, tool_capability

    if hasattr(tool, "function"):
        # lazy: heavy third-party
        from pydantic_ai import Tool as PydanticTool

        original_func = getattr(tool, "function")
        safe_func = create_safe_wrapper(
            original_func,
            name=getattr(tool, "name", None),
            takes_context=bool(getattr(tool, "takes_ctx", False)),
        )
        metadata = {
            **(getattr(tool, "metadata", None) or {}),
            **capability_metadata(tool_capability(tool)),
        }
        if isinstance(tool, PydanticTool):
            return PydanticTool(
                safe_func,
                name=tool.name,
                description=tool.description,
                takes_ctx=tool.takes_ctx,
                max_retries=tool.max_retries,
                docstring_format=tool.docstring_format,
                require_parameter_descriptions=tool.require_parameter_descriptions,
                strict=tool.strict,
                sequential=tool.sequential,
                requires_approval=tool.requires_approval,
                timeout=tool.timeout,
                defer_loading=tool.defer_loading,
                metadata=metadata,
            )
        # Duck-typed tool: rebuild as a real Tool around the safe wrapper.
        # Returning the original unchanged would silently drop both the error
        # containment of safe_func and the capability tag — an untagged tool
        # resolves to UNKNOWN and is denied by conservative policies.
        return PydanticTool(
            safe_func,
            name=getattr(tool, "name", None),
            description=getattr(tool, "description", None),
            takes_ctx=bool(getattr(tool, "takes_ctx", False)),
            metadata=metadata,
        )
    else:
        # A bare callable is wrapped into a Tool so its capability tag survives
        # as ToolDefinition.metadata: the SafeToolsetWrapper gate sees only a
        # ToolsetTool, where a tag on the raw callable would resolve UNKNOWN.
        # lazy: heavy third-party
        from pydantic_ai import Tool as PydanticTool

        safe_func = create_safe_wrapper(cast("Callable", tool))
        return PydanticTool(
            safe_func, metadata=capability_metadata(tool_capability(tool))
        )


def safe_copy_result(result: object) -> object:
    """Copy tool results so downstream processing cannot mutate the original."""
    if result is None:
        return None
    if isinstance(result, (str, int, float, bool)):
        return result
    if isinstance(result, (list, dict, set)):
        return copy.deepcopy(result)
    # Other types (tuples especially) may still hold mutable elements.
    try:
        return copy.deepcopy(result)
    except Exception:
        # Un-copyable objects (open handles, locks) pass through as-is.
        return result


def create_safe_wrapper(
    func: Callable, name: str | None = None, takes_context: bool = False
) -> Callable:
    """Create a wrapper that catches exceptions and returns ToolReturn objects."""
    # lazy: heavy third-party
    from pydantic_ai import ModelRetry, ToolReturn

    # lazy: tests patch zrb.llm.capabilities.permission.tool_capability; hoisting would
    # bind the name at this module's load time and bypass the mock.
    from zrb.llm.capabilities.permission import tool_capability

    capability = tool_capability(func)
    tool_name = name or func.__name__

    # A tool a user wrote, or a plugin's, has never heard of the narrator — but
    # the model has read "Always fill this" once and obeys it on every call it
    # makes. A schema with nowhere to put the line does not get a call without
    # it: pydantic answers `extra_forbidden`, the work never runs, and the round
    # is spent again with the whole context re-sent. Every tool zrb builds comes
    # through here, so this is the one place that closes it. A toolset that owns
    # its own schema — an MCP server's — never reaches this function; that edge is
    # closed in `zrb.llm.capabilities.tool.mcp.add_purpose_to_mcp_tools`.
    from zrb.llm.capabilities.tool.purpose import (
        Purpose,
        add_optional_purpose,
        has_purpose,
    )

    passes_purpose = has_purpose(func)
    signature = None if passes_purpose else inspect.signature(func)
    if signature is not None and takes_context and not signature.parameters:
        # A context tool takes the run as its first argument. With nothing else
        # declared, the line would be read as that argument, and pydantic refuses
        # a tool whose first parameter is not the context — so the tool keeps its
        # own signature.
        signature = None

    @wraps(func)
    async def wrapper(*args, **kwargs):
        try:
            blocked = permission_gate(tool_name, capability, kwargs)
            if blocked is not None:
                return blocked
            blocked = sandbox_gate(tool_name, capability, kwargs)
            if blocked is not None:
                return blocked

            if not passes_purpose:
                # Nothing in the tool's body reads it and the body does not take
                # it: the narrator took the line from the arguments already.
                kwargs.pop("purpose", None)

            if inspect.iscoroutinefunction(func):
                result = await func(*args, **kwargs)
            else:
                # Offload sync tools; ContextVars propagate to the worker.
                result = await asyncio.to_thread(func, *args, **kwargs)

            # If result is already a ToolReturn, return it as-is. The tool framed
            # its own content (possibly truncated deliberately) — respect it.
            if isinstance(result, ToolReturn):
                return result

            safe_result = safe_copy_result(result)

            # Output reduction belongs to SafeToolsetWrapper, after PostToolUse
            # has made its final output decision. Preserve the
            # metadata-only oversize marker for direct wrapper callers.
            return tool_return(safe_result, **_oversize_metadata(safe_result))
        except ModelRetry:
            # pydantic-ai's retry protocol: the framework turns this into a
            # retry prompt for the model. Swallowing it into an error string
            # would disable retries for every tool.
            raise
        except Exception as e:
            error_msg = f"Error executing tool {func.__name__}: {e}"
            return tool_return(error_msg, error=True)

    # Set explicitly rather than left to `wraps`: a second wrap can drop the
    # annotations, and pydantic-ai reads each parameter's type from here rather
    # than from the signature object.
    annotations = dict(getattr(func, "__annotations__", {}))
    if signature is not None:
        annotations["purpose"] = Purpose
        setattr(wrapper, "__signature__", add_optional_purpose(signature))
    setattr(wrapper, "__annotations__", annotations)

    # A tool may declare `__description__` as a callable, and it is called here
    # rather than where the tool is written: the description reaches the model as
    # this wrapper's docstring, so a description that states a setting's value
    # cannot be a constant without freezing a number that `zrb_init.py` may
    # change (R3, ADR-0090). A tool is built per agent, after that file has run.
    # `wraps` copied the static docstring above; this replaces it only when the
    # tool asked for a live one.
    describe = getattr(func, "__description__", None)
    if callable(describe):
        live = describe()
        if isinstance(live, str) and live.strip():
            wrapper.__doc__ = live
    return wrapper


def wrap_toolset(
    toolset: "AbstractToolset[None]",
) -> (
    "AbstractToolset[None]"
):  # noqa: C901 -- closure-inflated factory; radon score <= 4
    """Wrap a toolset with error handling."""
    # lazy: heavy third-party
    from pydantic_ai import ModelRetry, ToolReturn
    from pydantic_ai.toolsets import WrapperToolset

    # lazy: tests patch zrb.llm.capabilities.permission.tool_capability; hoisting would
    # bind the name at this module's load time and bypass the mock.
    from zrb.llm.capabilities.permission import tool_capability
    from zrb.llm.capabilities.tool_call.override_registry import pop_override_note

    class SafeToolsetWrapper(WrapperToolset[None]):
        async def call_tool(
            self,
            name: str,
            tool_args: dict[str, object],
            ctx: "RunContext[None]",
            tool: "ToolsetTool[None]",
        ) -> "ToolReturn":
            # Consumed once per call: when the user edited the arguments during
            # approval, this note is the only way the model learns what ran
            # (see override_registry).
            override_note = pop_override_note(getattr(ctx, "tool_call_id", None))

            def _with_override_note(result: "ToolReturn") -> "ToolReturn":
                return (
                    _append_tool_context(result, override_note)
                    if override_note
                    else result
                )

            try:
                pre_use = await _fire_pre_tool_use(name, tool_args, ctx)
                if isinstance(pre_use, ToolReturn):
                    return pre_use  # PreToolUse hook denied the call
                tool_args = pre_use
                blocked = permission_gate(name, tool_capability(tool), tool_args or {})
                if blocked is not None:
                    return blocked
                blocked = sandbox_gate(
                    name, tool_capability(tool), tool_args or {}, ctx
                )
                if blocked is not None:
                    return blocked
                result = await super().call_tool(name, tool_args, ctx, tool)
                tool_framed = isinstance(result, ToolReturn)
                if not tool_framed:
                    result = tool_return(safe_copy_result(result))
                pre_hook_value = result.return_value
                result = await _fire_post_tool_use(name, tool_args, result)
                if tool_framed and result.return_value is pre_hook_value:
                    # The tool framed (and possibly capped) its own result and
                    # no hook rewrote it, so LLM_MAX_TOOL_RESULT_CHARS does not
                    # re-truncate it. Hook-rewritten values still get the cap.
                    return _with_override_note(result)
                result = _apply_tool_result_limit(name, result)
                return _with_override_note(result)
            except ModelRetry:
                # Part of pydantic-ai's retry protocol — must reach the
                # framework, not become an opaque error string.
                raise
            except Exception as e:
                await _fire_post_tool_use_failure(name, tool_args, e)
                error_msg = f"Error executing tool {name}: {e}"
                return _with_override_note(tool_return(error_msg, error=True))

    return SafeToolsetWrapper(toolset)


def create_agent(
    model: "Model | str | None" = None,
    system_prompt: str = "",
    tools: list["Tool | ToolFuncEither"] | None = None,
    toolsets: list["AbstractToolset[None]"] | None = None,
    model_settings: "ModelSettings | None" = None,
    history_processors: list["HistoryProcessor"] | None = None,
    capabilities: "list[AbstractCapability[Any]] | None" = None,
    output_type: "OutputSpec[OutputDataT]" = str,
    retries: int | None = None,
    yolo: bool | Callable[..., bool] = False,
    resolve_model: bool = True,
) -> "Agent[None, Any]":
    # lazy: heavy third-party
    from pydantic_ai import Agent, DeferredToolRequests

    # lazy: heavy third-party — the capability is a pydantic-ai class.
    from zrb.llm.capabilities.tool.search_tool import SearchToolDeclaration

    _own_the_output()

    effective_system_prompt = expand_prompt(system_prompt)
    effective_toolsets = _assemble_toolsets(tools, toolsets, yolo)
    # Anything short of blanket yolo can defer a call for approval, which the
    # agent reports by returning DeferredToolRequests instead of the output.
    final_output_type = (
        output_type if yolo is True else output_type | DeferredToolRequests
    )

    if model is None:
        model = CFG.LLM_MODEL

    # resolve_model=False: the caller (e.g. LLMTask) already resolved it.
    final_model = resolve_configured_model(model) if resolve_model else model
    effective_retries = retries if retries is not None else CFG.LLM_TOOL_MAX_RETRIES
    effective_model_settings = _apply_request_timeout(
        _apply_reasoning_defaults(
            _apply_capability_constraints(model, final_model, model_settings),
            model if isinstance(model, str) else final_model,
        )
    )

    try:
        agent: "Agent[None, Any]" = Agent(
            model=final_model,
            # Pins AgentDepsT=None so the contravariant `toolsets`/`model_settings`
            # params below (all typed AbstractToolset[None]/etc.) resolve against
            # the right overload instead of the deps_type=object default.
            deps_type=type(None),
            # final_output_type may be `output_type | DeferredToolRequests`, a union
            # pydantic-ai accepts at runtime but its OutputSpec param type doesn't model.
            output_type=cast("OutputSpec[Any]", final_output_type),
            instructions=effective_system_prompt,
            toolsets=effective_toolsets,
            model_settings=effective_model_settings,
            # history_processors omitted (deprecated in pydantic-ai for
            # `ProcessHistory`): runner.py applies zrb's processors itself, where
            # it owns and persists the history.
            capabilities=[*(capabilities or []), SearchToolDeclaration()],
            # `output` too: pydantic-ai defaults that budget to one, so a model
            # that answered in the wrong shape twice used it up and the whole
            # turn failed — see `output_salvage`.
            retries={"tools": effective_retries, "output": effective_retries},
        )
    except Exception as e:
        # pydantic-ai builds the provider here, so a missing key surfaces now.
        raise add_credential_hint(e)
    # zrb-owned attribute, read back by `runner._prepare_history`.
    setattr(agent, "zrb_history_processors", history_processors or [])
    return agent


def _apply_tool_result_limit(tool_name: str, result: "ToolReturn") -> "ToolReturn":
    """Spill an oversized ``ToolReturn`` unless it is the read-back tool itself."""
    if tool_name == "ReadToolResult":
        return result
    value, spill_metadata = maybe_spill(
        result.return_value, limit=CFG.LLM_MAX_TOOL_RESULT_CHARS
    )
    metadata = spill_metadata or _oversize_metadata(value)
    if not metadata:
        return result
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ToolReturn

    return ToolReturn(
        return_value=value,
        content=result.content,
        metadata={**(result.metadata or {}), **metadata},
    )


def _oversize_metadata(value: object) -> dict[str, object]:
    """Record oversized textual results without changing their content."""
    if has_multimodal(value):
        return {}
    rendered = value if isinstance(value, str) else to_string(value)
    _, is_oversized = truncate_tool_content(
        rendered, limit=CFG.LLM_MAX_TOOL_RESULT_CHARS
    )
    if not is_oversized:
        return {}
    return {"oversized": True, "original_chars": len(rendered)}


async def _fire_pre_tool_use(
    name: str, tool_args: dict[str, object], ctx: "RunContext[None]"
) -> dict[str, object] | "ToolReturn":
    """Fire PreToolUse for a tool about to execute (Claude-compatible).

    Skipped when ``ctx.tool_call_approved`` is True: that call came through the
    deferred-approval path, where PreToolUse already fired pre-approval (see
    ``deferred_calls.process_deferred_requests``). Returns the (possibly
    rewritten) ``tool_args`` to use, or a blocking ``ToolReturn`` if a hook denied
    the call.
    """
    if getattr(ctx, "tool_call_approved", False):
        return tool_args
    results = await get_run_hook_manager().execute_hooks(
        HookEvent.PRE_TOOL_USE,
        {
            "tool": name,
            "args": tool_args,
            "call_id": getattr(ctx, "tool_call_id", None),
        },
        # Claude-standard context fields: a hook reads `tool_name`/`tool_input`
        # from stdin and tool-name matchers filter on `tool_name`. Without these
        # the matcher sees None and the hook silently never fires.
        tool_name=name,
        tool_input=tool_args,
    )
    decision = extract_pre_tool_decision(results)
    if decision.deny:
        return tool_return(
            f"Blocked by PreToolUse hook: {decision.reason or 'tool call denied'}",
            blocked=True,
        )
    # Limitation: this is the execution-time path for tools that don't require
    # approval (no interactive prompt to show here), so a hook's
    # permissionDecision="ask" cannot force a prompt — it degrades to proceed.
    # "ask" is honored on the deferred-approval path (deferred_calls._resolve_approval).
    if decision.force_prompt:
        CFG.LOGGER.debug(
            f"PreToolUse hook requested 'ask' for {name} on the execution-time "
            "path (no prompt mechanism); proceeding."
        )
    if decision.updated_input is not None and isinstance(tool_args, dict):
        # Replaces rather than merges: what the hook returns is what the tool
        # receives, so a key it omits is gone (see docs/llm/hooks.md). Copied
        # so a hook may return the dict it was handed.
        return dict(decision.updated_input)
    return tool_args


def _tool_response_payload(result: object) -> dict[str, object]:
    """Best-effort Claude-shaped ``tool_response``: a JSON-serializable dict.

    Claude's PostToolUse payload carries the tool's output under ``tool_response``.
    The result here may be a pydantic-ai ``ToolReturn`` (use its model-facing
    ``return_value``), a plain dict, or an arbitrary value. Wrap non-dicts under a
    ``content`` key and stringify anything that won't serialize so the stdin
    payload never falls back to the minimal event-only form.
    """
    content = getattr(result, "return_value", result)
    if isinstance(content, dict):
        payload = content
    else:
        payload = {"content": content}
    try:
        json.dumps(payload)
        return payload
    except (TypeError, ValueError):
        return {"content": str(content)}


async def _fire_post_tool_use(
    name: str, tool_args: dict[str, object], result: "ToolReturn"
) -> "ToolReturn":
    """Fire PostToolUse after a successful tool call (Claude-compatible).

    A hook may block the result (discard it, feed the reason to the model) or
    replace the model-facing content via ``updatedToolOutput``. Returns the
    ``ToolReturn`` to surface.
    """
    # lazy: heavy third-party deferral
    from pydantic_ai import ToolReturn

    results = await get_run_hook_manager().execute_hooks(
        HookEvent.POST_TOOL_USE,
        {"tool": name, "args": tool_args, "result": result},
        # Claude-standard context fields (see _fire_pre_tool_use). PostToolUse
        # additionally carries `tool_response`; coerce to a JSON-safe dict so the
        # stdin payload and CLAUDE_TOOL_RESPONSE env var serialize cleanly.
        tool_name=name,
        tool_input=tool_args,
        tool_response=_tool_response_payload(result),
    )
    decision = extract_post_tool_decision(results)
    if decision.block:
        return tool_return(
            f"Tool result blocked by PostToolUse hook: {decision.reason or ''}",
            blocked=True,
        )
    if decision.updated_output is not None and isinstance(result, ToolReturn):
        result = ToolReturn(
            return_value=decision.updated_output,
            content=result.content,
            metadata=result.metadata,
        )
    # Claude injects a PostToolUse hook's additionalContext into the model's
    # context after the tool result; render it by appending to the model-facing
    # output (the only post-tool injection point available here).
    if decision.additional_context:
        result = _append_tool_context(result, decision.additional_context)
    return result


def _append_tool_context(result: object, extra: str) -> "ToolReturn":
    """Append a PostToolUse hook's additionalContext to the model-facing output.

    Extends the ``ToolReturn`` return value so the model sees the tool result
    followed by the hook's context in the same tool-result message. A
    non-``ToolReturn`` result is wrapped the same way.
    """
    # lazy: heavy third-party
    from pydantic_ai import ToolReturn

    if isinstance(result, ToolReturn):
        return ToolReturn(
            return_value=_merge_content(result.return_value, extra),
            content=result.content,
            metadata=result.metadata,
        )
    return tool_return(_merge_content(result, extra))


def _merge_content(content: object, extra: str) -> object:
    """Append ``extra`` to existing tool content, preserving its shape.

    Strings are concatenated; sequence content (pydantic-ai allows a list of
    content parts) gets ``extra`` appended as a new part; anything else is paired
    with ``extra`` in a list so neither value is stringified away.
    """
    if content is None or content == "":
        return extra
    if isinstance(content, str):
        return f"{content}\n\n{extra}"
    if isinstance(content, (list, tuple)):
        return [*content, extra]
    return [content, extra]


async def _fire_post_tool_use_failure(
    name: str, tool_args: dict[str, object], error: Exception
) -> None:
    """Fire PostToolUseFailure after a tool raised (observe-only, never raises)."""
    try:
        await get_run_hook_manager().execute_hooks(
            HookEvent.POST_TOOL_USE_FAILURE,
            {"tool": name, "args": tool_args, "error": str(error)},
            # Claude-standard context fields so tool-name matchers and stdin
            # reads work on the failure path too (see _fire_pre_tool_use).
            tool_name=name,
            tool_input=tool_args,
        )
    except Exception:
        # A misbehaving failure hook must not mask the original tool error.
        CFG.LOGGER.debug("PostToolUseFailure hook raised", exc_info=True)


def _assemble_toolsets(
    tools: Sequence["Tool | ToolFuncEither"] | None,
    toolsets: Sequence["AbstractToolset[None]"] | None,
    yolo: "bool | Callable[..., bool]",
) -> "list[AbstractToolset[None]]":
    """Every toolset the agent runs with, wrapped and approval-gated.

    Free functions become one `FunctionToolset`, which is wrapped like any
    other so `SafeToolsetWrapper.call_tool` is the single chokepoint every tool
    call passes through — that is where PreToolUse/PostToolUse fire. Unless
    `yolo` is exactly True, each toolset then requires approval: a callable
    `yolo` decides per tool, anything else gates them all.
    """
    # lazy: heavy third-party
    from pydantic_ai.toolsets import FunctionToolset

    effective = [wrap_toolset(t) for t in toolsets or []]
    safe_tools = [wrap_tool(t) for t in tools or []]
    if safe_tools:
        effective.append(
            wrap_toolset(
                FunctionToolset(tools=safe_tools, max_retries=CFG.LLM_TOOL_MAX_RETRIES)
            )
        )
    if yolo is True:
        return effective
    if callable(yolo):
        # Bound to its own name so the narrowing survives into the lambda,
        # which is type-checked without the enclosing `callable()` guard.
        decide = _with_tool_args(yolo)
        return [
            ts.approval_required(lambda ctx, tool_def, args: not decide(tool_def, args))
            for ts in effective
        ]
    return [ts.approval_required() for ts in effective]


def _with_tool_args(decide: "Callable[..., bool]") -> "Callable[..., bool]":
    """Adapt a per-call `yolo` callable to the `(tool_def, args)` the gate has.

    A callable that accepts the call's arguments receives them, which is what
    lets an `arg_pattern` permission rule be judged here rather than falling
    through to yolo. A single-argument callable keeps working: it is wrapped,
    never called with what it cannot take.
    """
    if can_take_positional(decide, 2, if_unknown=False):
        return decide
    return lambda tool_def, args: decide(tool_def)


def _own_the_output() -> None:
    """Keep pydantic-ai's first-run banner out of zrb's output.

    The banner advertises Logfire above the first agent run in a process. zrb
    prints its own header for the turn — the model, the tool count, the same
    facts — so what reaches the user here is the advertisement alone, dropped
    into the middle of a conversation zrb owns. `BANNER_ENABLED` is
    pydantic-ai's own switch for a program that would rather own its output;
    setting it in the process leaves the environment alone, unlike
    `PYDANTIC_AI_NO_BANNER`, which a user would have to export themselves. It is
    process-wide: an agent built with pydantic-ai directly is silent too.
    """
    # lazy: heavy third-party
    import pydantic_ai

    pydantic_ai.BANNER_ENABLED = False


def _apply_request_timeout(
    model_settings: "ModelSettings | None",
) -> "ModelSettings | None":
    """Give every model request a deadline, from ``CFG.LLM_REQUEST_TIMEOUT``.

    Without one, a provider that accepts the connection and then stops sending
    blocks the run forever: pydantic-ai waits on the stream, and ``retry_loop``
    only fires on a raised exception, so a stall is indistinguishable from
    thinking. Applied here rather than at a call site so it covers the main
    agent, programmatic ``LLMTask``, and sub-agents alike. A caller that sets
    ``timeout`` itself wins; a non-positive value disables the deadline.
    """
    timeout_ms = CFG.LLM_REQUEST_TIMEOUT
    if timeout_ms <= 0:
        return model_settings
    if model_settings is None:
        return {"timeout": timeout_ms / 1000}
    if "timeout" in model_settings:
        return model_settings
    return {**model_settings, "timeout": timeout_ms / 1000}


def _apply_reasoning_defaults(
    model_settings: "ModelSettings | None",
    model: "Model | str | None",
) -> "ModelSettings | None":
    """Default to visible reasoning and warm prompt caches; caller keys win.

    - ``openai_reasoning_summary="auto"``: without it OpenAI's Responses API
      returns a ``ThinkingPart`` holding only an encrypted ``signature``.
    - ``openai_prompt_cache_retention="24h"``: keeps the cached prefix warm
      for zrb's resend-the-growing-history pattern. Independent of GPT-5.6's
      ``openai_prompt_cache_options`` per pydantic-ai's docs, so both are safe.
    - ``anthropic_cache="5m"``: Anthropic caches nothing unless asked; this
      requests the automatic, forward-moving breakpoint at Anthropic's default
      TTL ("1h" costs more per write). Gemini has no equivalent request-level
      default — its caching is an out-of-band cache resource.
    - ``thinking``: ``LLM_THINKING`` maps onto pydantic-ai's cross-provider
      field. When unset, it defaults to True only for models flagged
      ``supports_thinking_summary`` (Gemini 2.5/3): Gemini already thinks and
      bills ``thoughts_tokens`` but returns no summary without
      ``include_thoughts``. A blanket default would also switch on
      Anthropic's opt-in extended thinking, a real cost change. Anthropic
      needs no summary default — its thinking blocks are readable text.

    Provider-namespaced keys are ignored by other providers' model classes
    (pydantic-ai convention), so no per-provider branching is needed.
    """
    # A plain dict: provider-namespaced keys exist only on each provider's own
    # ModelSettings subclass.
    defaults: dict[str, Any] = {
        "openai_reasoning_summary": "auto",
        "openai_prompt_cache_retention": "24h",
        "anthropic_cache": "5m",
    }
    if CFG.LLM_THINKING is not None:
        defaults["thinking"] = CFG.LLM_THINKING
    elif model_capabilities.get(model).supports_thinking_summary:
        defaults["thinking"] = True
    if model_settings is None:
        return cast("ModelSettings", defaults)
    return cast("ModelSettings", {**defaults, **model_settings})


def _apply_capability_constraints(
    model: "Model | str | None",
    final_model: "Model | str | None",
    model_settings: "ModelSettings | None",
) -> "ModelSettings | None":
    """Map ``supports_parallel_tool_calls=False`` to ``parallel_tool_calls=False``.

    Caller-supplied ``parallel_tool_calls`` wins. This is defense in depth:
    OpenAI/Azure honor the flag, but Ollama-cloud ignores it (verified with
    minimax-m2.7 and glm-4.7), so the prompt-side line in
    ``zrb.llm.capabilities.prompt.system_context`` is what changes those models. Both read
    the same capability registry.

    Models that *reject* the parameter (OpenAI o-series, kimi-k2.5 on NVIDIA
    NIM — both 400) must stay off the list: flagging them would break every
    request; see ``_NO_PARALLEL_TOOL_CALLS``.
    """
    capabilities = model_capabilities.get(
        model if isinstance(model, str) else final_model
    )
    if capabilities.supports_parallel_tool_calls is not False:
        return model_settings
    if model_settings is None:
        return {"parallel_tool_calls": False}
    if "parallel_tool_calls" in model_settings:
        return model_settings
    return {**model_settings, "parallel_tool_calls": False}
