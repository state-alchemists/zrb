"""Pure setup helpers for the agent run loop.

Resolves the effective UI / tool-confirmation / yolo / approval-channel /
hook-manager dependencies, binds run-scoped ``ContextVar``s, logs the startup
state, and wires the print + event handlers. They live here so the run loop
itself stays focused on driving ``pydantic_ai.Agent``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.capabilities.approval.approval_channel import current_approval_channel
from zrb.llm.capabilities.approval.multiplex_approval_channel import (
    MultiplexApprovalChannel,
)
from zrb.llm.capabilities.approval.terminal_approval_channel import (
    TerminalApprovalChannel,
)
from zrb.llm.capabilities.hook.manager import hook_manager as default_hook_manager
from zrb.llm.contracts.shared.agent_state import (
    current_hook_manager,
    current_model,
    current_small_model,
    current_tool_confirmation,
    current_ui,
    current_yolo,
    override_run_scope,
)
from zrb.llm.presentation.ui.fallback.resolution import get_main_ui, resolve_ui
from zrb.util.contextvar_scope import scoped

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI


def bind_contextvar(stack: ExitStack, var: ContextVar, value: Any) -> None:
    """Bind `var` to `value` for the life of `stack` (via `scoped()`).

    Keeps ContextVar set/reset symmetric and exception-safe across the run.
    """
    stack.enter_context(scoped(var, value))


@contextmanager
def session_model_scope(ui: "AnyUI | list[AnyUI] | None") -> "Iterator[None]":
    """Bind a session's model overrides — `/model small` and `/model` — as a run does.

    A run binds these while it runs (`runner.py`), which is what makes
    `/model small <name>` reach the model resolver's precedence chain. A path
    that resolves a model *outside* a run has to bind them itself or it falls
    through to `CFG` — `/compress` is handled by the task before `run_agent`
    exists, and the summarizer is the consumer users most expect `/model small`
    to reach.

    *ui* is the session's UI, or the list of UIs a task holds; a list is
    combined exactly as `resolve_context_dependencies` combines it, so both
    paths see the same UI.

    Only non-`None` values are bound, so an enclosing run's binding is never
    replaced by nothing.
    """
    effective_ui = None if ui is None else resolve_ui(ui)
    with ExitStack() as stack:
        if effective_ui is not None:
            session = effective_ui.session
            if session.small_model is not None:
                bind_contextvar(stack, current_small_model, session.small_model)
                stack.enter_context(override_run_scope(small_model=session.small_model))
            if session.model is not None:
                bind_contextvar(stack, current_model, session.model)
                stack.enter_context(override_run_scope(model=session.model))
        yield


def resolve_context_dependencies(
    ui, tool_confirmation, yolo, approval_channel, hook_manager
):
    effective_ui = resolve_ui(ui if ui is not None else current_ui.get())

    effective_tool_confirmation = tool_confirmation or current_tool_confirmation.get()
    # A nested run inherits the manager its parent is running on, as it does the
    # UI, the confirmation mode and the approval channel: a deny rule a task
    # registered with `append_hook_factory` must bind a delegated sub-agent's
    # tools, which the process-wide singleton would not.
    effective_hook_manager = (
        hook_manager or current_hook_manager.get() or default_hook_manager
    )
    # None = inherit the parent run's YOLO state; an explicit False must stay
    # False (a nested run opting out) — `yolo or current_yolo.get()` would
    # coerce that False back into inheritance instead.
    effective_yolo = yolo if yolo is not None else current_yolo.get()
    effective_approval_channel = approval_channel or current_approval_channel.get()

    if effective_approval_channel is not None and effective_ui is not None:
        if not isinstance(effective_approval_channel, MultiplexApprovalChannel):
            ui_for_terminal = get_main_ui(effective_ui)
            CFG.LOGGER.debug(
                f"Creating TerminalApprovalChannel with UI: {ui_for_terminal}"
            )
            terminal_channel = TerminalApprovalChannel(ui_for_terminal)
            effective_approval_channel = MultiplexApprovalChannel(
                [terminal_channel, effective_approval_channel]
            )
            CFG.LOGGER.debug("Wrapped approval channel: CLI first, then Telegram")

    return (
        effective_ui,
        effective_tool_confirmation,
        effective_yolo,
        effective_approval_channel,
        effective_hook_manager,
    )


def log_startup(
    tool_confirmation,
    effective_tool_confirmation,
    approval_channel,
    effective_approval_channel,
):
    CFG.LOGGER.debug("run_agent === START ===")
    CFG.LOGGER.debug(f"tool_confirmation param: {tool_confirmation}")
    CFG.LOGGER.debug(
        f"current_tool_confirmation.get(): {current_tool_confirmation.get()}"
    )
    CFG.LOGGER.debug(f"effective_tool_confirmation: {effective_tool_confirmation}")
    CFG.LOGGER.debug(f"approval_channel param: {approval_channel}")
    CFG.LOGGER.debug(
        f"current_approval_channel.get(): {current_approval_channel.get()}"
    )
    CFG.LOGGER.debug(f"effective_approval_channel: {effective_approval_channel}")


def setup_print_and_events(print_fn, event_handler, effective_ui):
    effective_print_fn = print_fn
    if effective_print_fn == print and effective_ui:
        effective_print_fn = effective_ui.append_to_output

    effective_event_handler = event_handler
    if effective_event_handler is None:
        # lazy: zrb.llm.contracts.util.stream_response transitively pulls pydantic_ai;
        # keeping this lazy preserves cold-start latency.
        from zrb.llm.contracts.util.stream_response import create_event_handler

        def _event_print_fn(text: str, kind: str) -> None:
            effective_ui.append_to_output(text, end="", kind=kind)

        effective_event_handler = create_event_handler(
            _event_print_fn,
            show_tool_call_detail=CFG.LLM_SHOW_TOOL_CALL_DETAIL_ENABLED,
            show_tool_result=CFG.LLM_SHOW_TOOL_CALL_RESULT_ENABLED,
            usage_callback=effective_ui.session.accumulate_usage,
            tool_block_recorder=effective_ui.record_tool_call_block,
            on_thinking_start=effective_ui.mark_thinking_block_start,
            on_thinking_collapse=effective_ui.collapse_thinking_block,
            on_text_start=effective_ui.mark_text_block_start,
            on_text_collapse=effective_ui.collapse_text_block,
            on_text_settle=effective_ui.settle_text_block,
            # Not declared on `AnyUI`: a UI without it gets the stream's own
            # "Prepare tool parameters" line, which a no-op default would drop.
            on_tool_prepare_update=getattr(effective_ui, "update_tool_prepare", None),
            on_tool_call_start=effective_ui.tools.start_tool_call,
            on_tool_call_end=effective_ui.tools.end_tool_call,
        )
    # The column a settled block keeps is the stream's own: told once, here,
    # rather than as an argument to the documented one-argument
    # `settle_text_block(source)` hook. A UI that keeps its own layout ignores it.
    continuation = getattr(effective_event_handler, "continuation", "")
    if continuation:
        effective_ui.set_stream_indentation(continuation)
    return effective_print_fn, effective_event_handler
