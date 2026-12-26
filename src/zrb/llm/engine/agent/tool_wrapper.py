"""Safe wrappers for agent tools and toolsets: gates, hooks, and result spill."""

from __future__ import annotations

import asyncio
import copy
import inspect
from collections.abc import Callable
from functools import wraps
from typing import TYPE_CHECKING, cast

from zrb.config.config import CFG
from zrb.llm.contracts.shared.agent_tool_result import has_multimodal, tool_return
from zrb.llm.engine.agent.gates import permission_gate, sandbox_gate
from zrb.llm.engine.agent.spill import maybe_spill
from zrb.llm.engine.agent.tool_hooks import (
    append_tool_context,
    fire_post_tool_use,
    fire_post_tool_use_failure,
    fire_pre_tool_use,
)
from zrb.llm.engine.agent.truncate import truncate_tool_content
from zrb.util.string.conversion import to_string

if TYPE_CHECKING:
    from pydantic_ai import RunContext, Tool, ToolReturn
    from pydantic_ai.tools import ToolFuncEither
    from pydantic_ai.toolsets import AbstractToolset
    from pydantic_ai.toolsets.abstract import ToolsetTool


def wrap_tool(
    tool: "Tool | ToolFuncEither", guarded: bool = True
) -> "Tool | ToolFuncEither":
    """Wrap a tool with error handling and capability metadata.

    ``guarded=False`` leaves the gates and the error conversion to a
    ``wrap_toolset`` wrapper around the toolset that will hold the tool.
    """
    # lazy: tests patch zrb.llm.capabilities.permission.tool_capability; hoisting would
    # bind the name at this module's load time and bypass the mock.
    # lazy: heavy third-party
    from pydantic_ai import Tool as PydanticTool

    from zrb.llm.capabilities.permission import capability_metadata, tool_capability

    if not hasattr(tool, "function"):
        safe_func = create_safe_wrapper(cast("Callable", tool), guarded=guarded)
        return PydanticTool(
            safe_func, metadata=capability_metadata(tool_capability(tool))
        )

    original_func = getattr(tool, "function")
    safe_func = create_safe_wrapper(
        original_func,
        name=getattr(tool, "name", None),
        takes_context=bool(getattr(tool, "takes_ctx", False)),
        guarded=guarded,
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
    return PydanticTool(
        safe_func,
        name=getattr(tool, "name", None),
        description=getattr(tool, "description", None),
        takes_ctx=bool(getattr(tool, "takes_ctx", False)),
        metadata=metadata,
    )


def safe_copy_result(result: object) -> object:
    """Copy tool results so downstream processing cannot mutate the original."""
    if result is None or isinstance(result, (str, int, float, bool)):
        return result
    if isinstance(result, (list, dict, set)):
        return copy.deepcopy(result)
    try:
        return copy.deepcopy(result)
    except Exception:
        return result


def create_safe_wrapper(
    func: Callable,
    name: str | None = None,
    takes_context: bool = False,
    guarded: bool = True,
) -> Callable:
    """Create a wrapper that enforces gates, catches exceptions, and returns ToolReturn.

    ``guarded=False`` drops the gates and the exception catch, keeping purpose
    handling, thread offload and the ``ToolReturn`` framing. A tool inside a
    ``wrap_toolset`` wrapper uses it: ``SafeToolsetWrapper.call_tool`` already
    gates the call once, and it must see the raise to fire PostToolUseFailure
    (a catch here would hand it a successful-looking error result instead).
    """
    # lazy: heavy third-party
    from pydantic_ai import ModelRetry, ToolReturn

    # lazy: tests patch zrb.llm.capabilities.permission.tool_capability; hoisting would
    # bind the name at this module's load time and bypass the mock.
    from zrb.llm.capabilities.permission import tool_capability

    capability = tool_capability(func)
    tool_name = name or func.__name__
    passes_purpose, signature = _resolve_purpose_signature(func, takes_context)

    async def call_func(*args, **kwargs):
        if not passes_purpose:
            kwargs.pop("purpose", None)
        else:
            # The schema offers it as optional (`relax_purpose`); the body may not.
            kwargs.setdefault("purpose", "")
        if inspect.iscoroutinefunction(func):
            result = await func(*args, **kwargs)
        else:
            result = await asyncio.to_thread(func, *args, **kwargs)
        if isinstance(result, ToolReturn):
            return result
        safe_result = safe_copy_result(result)
        return tool_return(safe_result, **_get_oversize_metadata(safe_result))

    @wraps(func)
    async def wrapper(*args, **kwargs):
        if not guarded:
            return await call_func(*args, **kwargs)
        try:
            blocked = permission_gate(tool_name, capability, kwargs) or sandbox_gate(
                tool_name, capability, kwargs
            )
            if blocked is not None:
                return blocked
            return await call_func(*args, **kwargs)
        except ModelRetry:
            raise
        except Exception as e:
            return tool_return(f"Error executing tool {func.__name__}: {e}", error=True)

    _apply_wrapper_metadata(wrapper, func, signature)
    return wrapper


def wrap_toolset(
    toolset: "AbstractToolset[None]",
) -> (
    "AbstractToolset[None]"
):  # noqa: C901 -- closure-inflated factory; radon score <= 4
    """Wrap a toolset with hook, gate, error-handling, and output-spill protection."""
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
            override_note = pop_override_note(getattr(ctx, "tool_call_id", None))

            def _with_override_note(result: "ToolReturn") -> "ToolReturn":
                return (
                    append_tool_context(result, override_note)
                    if override_note
                    else result
                )

            try:
                pre_use = await fire_pre_tool_use(name, tool_args, ctx)
                if isinstance(pre_use, ToolReturn):
                    return pre_use
                tool_args = pre_use
                blocked = permission_gate(
                    name, tool_capability(tool), tool_args or {}
                ) or sandbox_gate(name, tool_capability(tool), tool_args or {}, ctx)
                if blocked is not None:
                    return blocked
                result = await super().call_tool(name, tool_args, ctx, tool)
                tool_framed = isinstance(result, ToolReturn)
                if not tool_framed:
                    result = tool_return(safe_copy_result(result))
                pre_hook_value = result.return_value
                result = await fire_post_tool_use(name, tool_args, result)
                if tool_framed and result.return_value is pre_hook_value:
                    return _with_override_note(result)
                return _with_override_note(_apply_tool_result_limit(name, result))
            except ModelRetry:
                raise
            except Exception as e:
                await fire_post_tool_use_failure(name, tool_args, e)
                return _with_override_note(
                    tool_return(f"Error executing tool {name}: {e}", error=True)
                )

    return SafeToolsetWrapper(toolset)


def _resolve_purpose_signature(
    func: Callable, takes_context: bool
) -> tuple[bool, inspect.Signature | None]:
    """Whether *func* declares ``purpose``, and the signature the model's schema uses.

    A declared ``purpose`` is relaxed to optional; a missing one is added, optional.
    ``None`` leaves the wrapper with *func*'s own signature.
    """
    # lazy: zrb internal (transitively imports pydantic)
    from zrb.llm.capabilities.tool.purpose import (
        add_optional_purpose,
        has_purpose,
        relax_purpose,
    )

    passes_purpose = has_purpose(func)
    if passes_purpose:
        try:
            own = inspect.signature(func)
        except (TypeError, ValueError):
            return passes_purpose, None
        relaxed = relax_purpose(own)
        return passes_purpose, None if relaxed is own else relaxed
    signature = inspect.signature(func)
    if takes_context and not signature.parameters:
        return passes_purpose, None
    return passes_purpose, add_optional_purpose(signature)


def _apply_wrapper_metadata(
    wrapper: Callable, func: Callable, signature: inspect.Signature | None
) -> None:
    """Attach annotations, the optional ``purpose`` signature, and live description."""
    annotations = dict(getattr(func, "__annotations__", {}))
    if signature is not None:
        # lazy: zrb internal (transitively imports pydantic)
        from zrb.llm.capabilities.tool.purpose import Purpose

        annotations.setdefault("purpose", Purpose)
        setattr(wrapper, "__signature__", signature)
    setattr(wrapper, "__annotations__", annotations)

    describe = getattr(func, "__description__", None)
    if callable(describe):
        live = describe()
        if isinstance(live, str) and live.strip():
            wrapper.__doc__ = live


def _apply_tool_result_limit(tool_name: str, result: "ToolReturn") -> "ToolReturn":
    """Spill an oversized ``ToolReturn`` unless it is the read-back tool itself."""
    if tool_name == "ReadToolResult":
        return result
    value, spill_metadata = maybe_spill(
        result.return_value, limit=CFG.LLM_MAX_TOOL_RESULT_CHARS
    )
    metadata = spill_metadata or _get_oversize_metadata(value)
    if not metadata:
        return result
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ToolReturn

    return ToolReturn(
        return_value=value,
        content=result.content,
        metadata={**(result.metadata or {}), **metadata},
    )


def _get_oversize_metadata(value: object) -> dict[str, object]:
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
