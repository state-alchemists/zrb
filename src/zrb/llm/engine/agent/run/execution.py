"""The run loop: one streamed round, its retries, and its continuation."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import get_run_llm_limiter
from zrb.llm.contracts.shared.agent_state import (
    AnyToolConfirmation,
)
from zrb.llm.contracts.shared.ambient_state import (
    current_reply_emotion,
)
from zrb.llm.contracts.shared.request_log import (
    REASON_CONTINUE,
    REASON_OPENING,
    REASON_RESUME,
    REASON_RETRY,
    record_round_requests,
)
from zrb.llm.contracts.shared.shell_cut import (
    get_run_shell_cut_signal,
)
from zrb.llm.contracts.shared.usage_log import (
    ContextComposition,
    pending_tool_call_ids,
)
from zrb.llm.contracts.util.spoken_reply import (
    SpokenReply,
    describe_output_call,
    render_spoken_reply,
    reply_from_body,
    spoken_line_from_body,
)
from zrb.llm.engine.agent.run.checkpoint_writer import (
    CheckpointWriter,
    create_checkpoint_writer,
    drain_checkpoints,
)
from zrb.llm.engine.agent.run.error_classifier import (
    add_credential_hint,
)
from zrb.llm.engine.agent.run.history_utils import (
    sanitize_history,
)
from zrb.llm.engine.agent.run.output_salvage import reply_to_keep
from zrb.llm.engine.agent.run.partial_run import PartialRunAccumulator
from zrb.llm.engine.agent.run.retry_loop import RetryState
from zrb.llm.engine.agent.run.round_budget import measure_round_budget
from zrb.llm.engine.agent.run.session_extension import (
    ExtensionState,
)
from zrb.llm.engine.agent.run.structured_output import (
    drop_rejected_output_calls,
)
from zrb.llm.engine.agent.run.turn_cursor import TurnCursor

if TYPE_CHECKING:
    from collections.abc import AsyncIterable

    from pydantic_ai import Agent, RunContext
    from pydantic_ai.agent import EventStreamHandler
    from pydantic_ai.models import Model

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
    from zrb.llm.engine.agent.run.typing_aliases import (
        CheckpointFn,
        History,
        PrintFn,
        PromptMessage,
        StreamEventHandler,
        UIEvent,
    )
    from zrb.llm.presentation.ui.any_ui import AnyUI

    # What a run hands back: the model's output (typed by the agent's own
    # `output_type`, so unknowable here) and the history it produced.
    AgentRunOutput = tuple[Any, History]


from zrb.llm.engine.agent.run.completion import (
    _finish_turn,
    _record_run_usage,
    _recover_from_stream_error,
    _resolve_crash_history,
    _resolve_deferred_requests,
    _retry_empty_completion,
)
from zrb.llm.engine.agent.run.turn_output import (
    _has_spoken_reply_output,
    _is_empty_turn_output,
    _prepare_send_history,
    _restore_unflattened_history,
)


async def _do_agent_run(
    agent: "Agent[None, Any]",
    cursor: TurnCursor,
    handler: "EventStreamHandler[None]",
    sandbox_deps: "SandboxPolicy | None",
    model: "Model | None" = None,
    send_history: History | None = None,
) -> Any:
    """Call `agent.run()` outside `_execution_loop`'s loop.

    Pyright workaround: inlined in the loop, `Agent.run`'s overloads are
    re-resolved on every narrowing pass.

    *model* is the paced wrapper the run spends its per-minute budget through;
    `None` leaves the agent's own model, which is what a mocked agent has.
    *send_history* overrides `cursor.history` only for the outbound provider
    request (for example, flattening undeclared `final_result` calls on a
    text-only turn without mutating the stored record).
    """
    # lazy: heavy third-party
    from pydantic_ai import UsageLimits

    # lazy: heavy third-party — the recorder is a pydantic-ai capability.
    from zrb.llm.contracts.shared.request_snapshot import (
        RecordRequest,
        remember_request,
    )

    recorder = RecordRequest()
    try:
        return await agent.run(
            cursor.message,
            message_history=cursor.history if send_history is None else send_history,
            deferred_tool_results=cursor.results,
            usage_limits=UsageLimits(request_limit=_request_limit()),
            event_stream_handler=handler,
            model=model,
            # deps_type is pinned to None (see create_agent); `sandbox_gate` reads
            # `ctx.deps` regardless.
            deps=cast(Any, sandbox_deps),
            capabilities=[recorder],
        )
    finally:
        if recorder.snapshot is not None:
            cursor.last_request = recorder.snapshot
            remember_request(recorder.snapshot)


async def _execution_loop(
    agent: "Agent[None, Any]",
    current_message: PromptMessage,
    current_history: History,
    print_fn: PrintFn,
    effective_event_handler: StreamEventHandler | None,
    effective_tool_confirmation: AnyToolConfirmation,
    effective_ui: AnyUI | None,
    effective_hook_manager: HookManager,
    effective_approval_channel: "AnyApprovalChannel | None",
    checkpoint_fn: CheckpointFn | None = None,
    sandbox_deps: "SandboxPolicy | None" = None,
    nested_run: bool = False,
    composition: "ContextComposition | None" = None,
    system_tokens: int = 0,
    model: "Model | None" = None,
    initial_accumulated: Sequence[object] = (),
) -> AgentRunOutput:
    # lazy: heavy third-party
    from pydantic_ai import DeferredToolRequests

    cursor = TurnCursor(
        history=current_history,
        message=current_message,
        run_history=current_history,
        accumulated=list(cast("History", initial_accumulated)),
        composition=composition,
    )
    retry_state = RetryState()
    extension_state = ExtensionState()
    partial_run = PartialRunAccumulator()
    checkpoint_writer = create_checkpoint_writer(checkpoint_fn)

    try:
        # What opened the next round. The turn opens on the prepared request;
        # every round after it opens on whatever sent the loop back — a failed
        # stream, an approval that arrived, or an extension that kept the turn
        # going — and says so on the request rows it writes.
        reason = REASON_OPENING
        while True:
            cursor.begin_round(
                sanitize_history(
                    cursor.history,
                    allow_orphaned_tool_calls=(cursor.results is not None),
                )
            )
            cursor.budget = measure_round_budget(
                cursor.history,
                get_run_llm_limiter(),
                requests_before=cursor.requests,
                trigger_tokens=CFG.LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD,
                system_tokens=system_tokens,
                message_window=CFG.LLM_HISTORY_SUMMARIZATION_WINDOW,
                # The history processors ran before this turn's first round and
                # will not run again inside it, so a round that resumes approved
                # calls is the one boundary where a rewrite would be wrong.
                is_result_pending=cursor.results is not None,
                gap_seconds=(
                    None
                    if cursor.last_round_at is None
                    else time.monotonic() - cursor.last_round_at
                ),
            )
            stream_error = await _stream_one_round(
                agent,
                cursor,
                partial_run,
                effective_ui,
                effective_event_handler,
                checkpoint_writer,
                sandbox_deps,
                reason=reason,
                model=model,
            )
            cursor.last_round_at = time.monotonic()

            if stream_error is not None:
                await _recover_from_stream_error(
                    stream_error,
                    retry_state,
                    cursor,
                    partial_run,
                    print_fn,
                    effective_hook_manager,
                )
                reason = REASON_RETRY
                continue

            if isinstance(cursor.output, DeferredToolRequests):
                if not await _resolve_deferred_requests(
                    cursor,
                    effective_tool_confirmation,
                    effective_ui,
                    effective_hook_manager,
                    effective_approval_channel,
                ):
                    # Approval pending out-of-band: the turn suspends (no
                    # STOP/SESSION_END) and resumes when the approval arrives.
                    return cursor.output, cursor.run_history
                reason = REASON_RESUME
                continue

            # Weak or overloaded providers sometimes return no text and no
            # tool call; regenerate a bounded number of times.
            if _is_empty_turn_output(cursor):
                _retry_empty_completion(retry_state, cursor, print_fn)
                reason = REASON_RETRY
                continue

            cursor.commit_round()
            finished = await _finish_turn(
                cursor, extension_state, effective_hook_manager, print_fn, nested_run
            )
            if finished is not None:
                return finished
            reason = REASON_CONTINUE
    except asyncio.CancelledError as ce:
        partial_run.is_interrupted = True
        setattr(ce, "zrb_partial_run", partial_run)
        raise
    except Exception as raised:
        e = add_credential_hint(raised)
        if e is not raised and hasattr(raised, "zrb_history"):
            setattr(e, "zrb_history", getattr(raised, "zrb_history"))
        partial_run.error = str(e)
        setattr(e, "zrb_partial_run", partial_run)
        if not hasattr(e, "zrb_history"):
            setattr(
                e,
                "zrb_history",
                _resolve_crash_history(partial_run, cursor.run_history),
            )
        raise e
    finally:
        # Drained here so a lagging write cannot land after the caller's
        # end-of-turn save.
        await drain_checkpoints(checkpoint_writer)


async def _stream_one_round(
    agent: "Agent[None, Any]",
    cursor: TurnCursor,
    partial_run: PartialRunAccumulator,
    effective_ui: AnyUI | None,
    effective_event_handler: StreamEventHandler | None,
    checkpoint_writer: "CheckpointWriter | None",
    sandbox_deps: "SandboxPolicy | None",
    *,
    reason: str,
    model: "Model | None" = None,
) -> Exception | None:
    """Run the agent once, recording its output on `cursor`.

    *reason* says what opened this round, and is filed on the request rows the
    round writes — the opening of a turn, a retry, a resume, or an extension
    keeping the turn going.

    Returns the exception the stream raised, for the caller's retry decision,
    or `None` when the round produced a result.
    """
    # lazy: heavy third-party
    from pydantic_ai import AgentRunResultEvent, DeferredToolRequests

    send_history, unflatten_prefix = _prepare_send_history(agent, cursor.history)
    handler = _create_event_stream_handler(
        effective_ui,
        effective_event_handler,
        partial_run,
        checkpoint_writer=checkpoint_writer,
        baseline_len=len(send_history),
        unflatten_prefix=unflatten_prefix,
    )
    started_at = time.monotonic()
    cursor.spoken = None
    cursor.emotion = ""
    cursor.spoken_from_body = False
    cursor.answer = ""
    try:
        # Docs: https://ai.pydantic.dev/agents/#streaming-all-events
        CFG.LOGGER.debug(f"Run started, current_results={cursor.results}")
        result = await _do_agent_run(
            agent, cursor, handler, sandbox_deps, model, send_history=send_history
        )
        cursor.output = result.output
        history = _restore_unflattened_history(result.all_messages(), unflatten_prefix)
        # A structured voice reply arrives as the output tool's call and its
        # return. The record keeps that exchange as the model produced it — the
        # call is the reply — while the turn renders it for the screen and
        # carries the call itself for everything that is not the screen.
        if isinstance(cursor.output, SpokenReply):
            reply = cursor.output
            cursor.output = render_spoken_reply(reply)
            cursor.answer = describe_output_call(reply.model_dump())
            cursor.spoken = reply.spoken.strip()
            cursor.emotion = reply.emotion
            current_reply_emotion.set(reply.emotion)
        elif (
            isinstance(cursor.output, str)
            and cursor.output.strip()
            and _has_spoken_reply_output(agent)
        ):
            # A voice turn that answered in prose. Text is a legal output beside
            # the shape, so this is the reply, not a draft the run rejected. It
            # names no line for the ear, so the ear gets its opening — the
            # fallback a reply without a block has always had — rather than the
            # silence an empty `spoken` would be, and the warning below is how
            # the miss stays visible instead of passing as a deliberate silence.
            #
            # A blank text is not a reply and is not handled here: left alone it
            # reaches the loop's empty-completion retry below, which regenerates
            # it a bounded number of times and then fails the turn naming the
            # provider. Raising inside the round would leave as a stream error
            # instead, past that recovery.
            reply = reply_from_body(cursor.output)
            cursor.output = render_spoken_reply(reply)
            # The line is spoken and not recorded: written on the record, the
            # renderer would quote it above the body it was cut from.
            spoken_line = spoken_line_from_body(reply.body)
            # No paragraph of it is prose — a reply that is all table or code.
            # `None` is "no voice fields", which sends the hook down the path
            # every reply without a line has taken: read, or repaired into one.
            cursor.spoken = spoken_line or None
            cursor.emotion = ""
            cursor.spoken_from_body = True
            current_reply_emotion.set("")
            read = (
                f"its opening ({len(spoken_line)} characters) is read in place "
                "of a spoken line"
                if spoken_line
                else "no paragraph of it is prose, so the reply is read whole"
            )
            CFG.LOGGER.warning(
                f"A voice turn answered in prose; the reply is shown and {read}."
            )
        CFG.LOGGER.debug(f"Got result, result_output type: {type(cursor.output)}")
        cursor.run_history = sanitize_history(
            drop_rejected_output_calls(history),
            allow_orphaned_tool_calls=isinstance(cursor.output, DeferredToolRequests),
        )
        _record_run_usage(
            result.response.model_name,
            result.usage,
            effective_ui,
            started_at,
            result.new_messages(),
            # Taken, not read: only the round that sends the prepared request
            # describes it, and this is that round the first time round.
            composition=cursor.take_composition(),
            turn=cursor.turn_id,
            budget=cursor.take_budget(),
            pending_call_ids=pending_tool_call_ids(cursor.output),
        )
        # After the sum, so a reader who has the turn's line can find the
        # requests that made it. The round's own messages are what it sent.
        record_round_requests(cursor, result.new_messages(), reason)
        if effective_event_handler:
            await effective_event_handler(AgentRunResultEvent(result=result))
        return None
    except Exception as stream_exc:
        kept = reply_to_keep(stream_exc, partial_run.latest_history)
        if kept:
            # The model never took the shape the turn asked for. Keep what it
            # wrote, and leave the voice empty: planning written while failing
            # to answer is not what the listener asked to hear.
            CFG.LOGGER.warning(
                "The model never answered in the expected shape; keeping the "
                f"{len(kept)} characters it wrote instead of failing the turn."
            )
            cursor.output = kept
            cursor.spoken = ""
            cursor.emotion = ""
            cursor.run_history = sanitize_history(partial_run.latest_history or [])
            return None
        return _explain_usage_limit(stream_exc)
    finally:
        _set_active_run_context(effective_ui, None)


def _create_event_stream_handler(
    effective_ui: AnyUI | None,
    effective_event_handler: StreamEventHandler | None,
    partial_run: PartialRunAccumulator,
    checkpoint_writer: CheckpointWriter | None = None,
    baseline_len: int = 0,
    unflatten_prefix: tuple[History, int] | None = None,
) -> "EventStreamHandler[None]":
    """Build the `event_stream_handler` for one `agent.run()` call.

    Registers the live `RunContext` on the UI so a mid-turn message can be
    steered into this run; the caller clears it after `agent.run()`.
    `checkpoint_writer` is offered a snapshot whenever `ctx.messages` grows and
    ends in a `ModelRequest` — a structurally complete history.
    """
    last_checkpoint_len = baseline_len

    async def _handler(
        ctx: "RunContext[None]", events: AsyncIterable["UIEvent"]
    ) -> None:
        nonlocal last_checkpoint_len
        _set_active_run_context(effective_ui, ctx)
        async for event in events:
            partial_run.record_event(event)
            # Live reference for the crash/cancel fallback in `_execution_loop`.
            partial_run.latest_history = _restore_unflattened_history(
                ctx.messages, unflatten_prefix
            )
            if effective_event_handler:
                await effective_event_handler(event)
            if _is_checkpoint_boundary(ctx.messages, last_checkpoint_len):
                last_checkpoint_len = len(ctx.messages)
                # A structurally complete history: the moment a message held in
                # the queue can join this turn and be read by its next request
                # (ADR-0078).
                _deliver_queued_messages(effective_ui)
                if checkpoint_writer is not None:
                    # Copy now: the source list keeps growing.
                    checkpoint_writer.submit(
                        list(
                            _restore_unflattened_history(ctx.messages, unflatten_prefix)
                        )
                    )

    return _handler


def _is_checkpoint_boundary(messages: History, last_checkpoint_len: int) -> bool:
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest

    return len(messages) > last_checkpoint_len and isinstance(
        messages[-1], ModelRequest
    )


def _deliver_queued_messages(effective_ui: AnyUI | None) -> None:
    """Hand the ready queued messages to this run, on a checkpoint boundary.

    A message typed while a turn runs joins that turn here instead of waiting
    for it to end: the history is complete, so the request being assembled reads
    it. Only entries the queue calls ready go — not the one the user is editing,
    and none inside its grace window — and nothing is interrupted, since the
    model is asking again anyway. A UI that cannot deliver (a custom one, or one
    with no queue) reports that nothing moved.

    Nothing is caught here: delivering is queue bookkeeping plus a UI's echo
    redraw, and each of those guards its own failure — swallowing a new class of
    error to keep the turn alive would hide the reason it was thrown.
    """
    if effective_ui is not None:
        effective_ui.input.deliver_queued_messages_early()


def _set_active_run_context(
    effective_ui: AnyUI | None, ctx: "RunContext[None] | None"
) -> None:
    """Best-effort: not every `AnyUI` implementer supports steering.

    The run's cut signal is published beside it, and both are read through the
    same UI the keybinding handler already has — the handler runs in the UI's
    task, where the run's context variables are not visible.
    """
    if effective_ui is None:
        return
    signal = get_run_shell_cut_signal() if ctx is not None else None
    for name, value in (("active_run_context", ctx), ("shell_cut_signal", signal)):
        try:
            setattr(effective_ui, name, value)
        except AttributeError:
            pass


def _request_limit() -> int | None:
    """The per-run model-request cap, or ``None`` when disabled."""
    limit = CFG.LLM_MAX_REQUEST_PER_RUN
    return limit if limit > 0 else None


def _explain_usage_limit(exc: Exception) -> Exception:
    """Turn pydantic-ai's request-limit error into an actionable halt.

    A ``RuntimeError`` is not retryable in ``handle_stream_error``, so the run
    halts instead of re-hitting the cap.
    """
    # lazy: heavy third-party
    from pydantic_ai.exceptions import UsageLimitExceeded

    if not isinstance(exc, UsageLimitExceeded):
        return exc
    return RuntimeError(
        f"Stopped after {CFG.LLM_MAX_REQUEST_PER_RUN} model requests in one run "
        f"({CFG.ENV_PREFIX}_LLM_MAX_REQUEST_PER_RUN). This cap exists to catch a "
        "run that is repeating itself rather than progressing — check the work "
        "done so far before raising it, since a higher cap on a loop that is not "
        "converging only spends more tokens. Set it to 0 to disable."
    )
