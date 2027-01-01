"""The run loop: one streamed round, its retries, and its continuation."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from zrb.config.config import CFG
from zrb.llm.contracts.config.limiter import get_run_llm_limiter
from zrb.llm.contracts.shared.request_log import (
    REASON_CONTINUE,
    REASON_OPENING,
    REASON_RESUME,
    REASON_RETRY,
    record_round_requests,
)
from zrb.llm.contracts.shared.turn_trace import label_model, trace_event
from zrb.llm.contracts.shared.usage_log import (
    ContextComposition,
    get_elapsed_ms,
    pending_tool_call_ids,
)
from zrb.llm.engine.agent.run.checkpoint_writer import (
    CheckpointWriter,
    create_checkpoint_writer,
    drain_checkpoints,
)
from zrb.llm.engine.agent.run.completion import (
    _finish_turn,
    _has_resolved_deferred_requests,
    _record_run_usage,
    _recover_from_stream_error,
    _resolve_crash_history,
    _retry_empty_completion,
)
from zrb.llm.engine.agent.run.error_classifier import add_credential_hint
from zrb.llm.engine.agent.run.event_stream import create_event_stream_handler
from zrb.llm.engine.agent.run.history_utils import sanitize_history
from zrb.llm.engine.agent.run.output_salvage import reply_to_keep
from zrb.llm.engine.agent.run.partial_run import PartialRunAccumulator
from zrb.llm.engine.agent.run.retry_loop import RetryState
from zrb.llm.engine.agent.run.round_budget import measure_round_budget
from zrb.llm.engine.agent.run.session_extension import ExtensionState
from zrb.llm.engine.agent.run.structured_output import drop_rejected_output_calls
from zrb.llm.engine.agent.run.turn_cursor import TurnCursor
from zrb.llm.engine.agent.run.turn_output import (
    _is_empty_turn_output,
    _prepare_send_history,
    apply_spoken_reply_output,
    restore_unflattened_history,
)

if TYPE_CHECKING:
    from pydantic_ai import Agent, AgentRunResult
    from pydantic_ai.agent import EventStreamHandler
    from pydantic_ai.models import Model

    from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
    from zrb.llm.engine.agent.run.environment import RunEnvironment
    from zrb.llm.engine.agent.run.typing_aliases import (
        CheckpointFn,
        History,
        PrintFn,
        PromptMessage,
        StreamEventHandler,
    )
    from zrb.llm.presentation.ui.any_ui import AnyUI

    # What a run hands back: the model's output (typed by the agent's own
    # `output_type`, so unknowable here) and the history it produced.
    AgentRunOutput = tuple[Any, History]


async def run_execution_loop(
    agent: "Agent[None, Any]",
    current_message: PromptMessage,
    current_history: History,
    env: RunEnvironment,
    print_fn: PrintFn,
    event_handler: StreamEventHandler | None,
    checkpoint_fn: CheckpointFn | None = None,
    composition: "ContextComposition | None" = None,
    system_tokens: int = 0,
    model: "Model | None" = None,
    initial_accumulated: Sequence[object] = (),
) -> AgentRunOutput:
    """Run rounds until the turn finishes, suspends for approval, or fails."""
    cursor = TurnCursor(
        history=current_history,
        message=current_message,
        run_history=current_history,
        accumulated=list(cast("History", initial_accumulated)),
        composition=composition,
    )
    loop = _TurnLoop(
        agent, cursor, env, print_fn, event_handler, checkpoint_fn, system_tokens, model
    )
    return await loop.run()


class _TurnLoop:
    """The rounds of one turn and the state they share."""

    def __init__(
        self,
        agent: "Agent[None, Any]",
        cursor: TurnCursor,
        env: RunEnvironment,
        print_fn: PrintFn,
        event_handler: StreamEventHandler | None,
        checkpoint_fn: CheckpointFn | None,
        system_tokens: int,
        model: "Model | None",
    ) -> None:
        self._agent = agent
        self._cursor = cursor
        self._env = env
        self._print_fn = print_fn
        self._event_handler = event_handler
        self._system_tokens = system_tokens
        self._model = model
        self._retry_state = RetryState()
        self._extension_state = ExtensionState()
        self._partial_run = PartialRunAccumulator()
        self._checkpoint_writer = create_checkpoint_writer(checkpoint_fn)

    async def run(self) -> AgentRunOutput:
        started_at = time.monotonic()
        trace_event(
            "turn_start",
            model=label_model(self._model or getattr(self._agent, "model", None)),
            history_messages=len(self._cursor.history),
        )
        outcome = "finished"
        try:
            # What opened the next round: the turn opens on the prepared
            # request, and every round after it on whatever sent the loop back
            # (a failed stream, an arrived approval, a kept-going extension).
            # The reason is filed on the request rows the round writes.
            reason = REASON_OPENING
            while True:
                reason, finished = await self._run_round(reason)
                if finished is not None:
                    return finished
        except asyncio.CancelledError as ce:
            outcome = "cancelled"
            self._partial_run.is_interrupted = True
            setattr(ce, "zrb_partial_run", self._partial_run)
            raise
        except Exception as raised:
            outcome = "failed"
            raise _attach_crash_metadata(raised, self._partial_run, self._cursor)
        finally:
            trace_event(
                "turn_end",
                outcome=outcome,
                duration_ms=get_elapsed_ms(started_at),
                requests=self._cursor.requests,
            )
            # Drained here so a lagging write cannot land after the caller's
            # end-of-turn save.
            await drain_checkpoints(self._checkpoint_writer)

    async def _run_round(self, reason: str) -> "tuple[str, AgentRunOutput | None]":
        """One round: the next round's reason, and the turn's result once it ends."""
        # lazy: heavy third-party
        from pydantic_ai import DeferredToolRequests

        cursor = self._cursor
        cursor.begin_round(
            sanitize_history(
                cursor.history,
                allow_orphaned_tool_calls=(cursor.results is not None),
            )
        )
        cursor.budget = _measure_turn_round_budget(cursor, self._system_tokens)
        stream_error = await _stream_one_round(
            self._agent,
            cursor,
            self._partial_run,
            self._env.ui,
            self._event_handler,
            self._checkpoint_writer,
            self._env.sandbox_policy,
            reason=reason,
            model=self._model,
        )
        cursor.last_round_at = time.monotonic()

        if stream_error is not None:
            await _recover_from_stream_error(
                stream_error,
                self._retry_state,
                cursor,
                self._partial_run,
                self._print_fn,
                self._env.hook_manager,
            )
            return REASON_RETRY, None
        if isinstance(cursor.output, DeferredToolRequests):
            return await self._resume_deferred_requests()
        # Weak or overloaded providers sometimes return no text and no tool
        # call; regenerate a bounded number of times.
        if _is_empty_turn_output(
            cursor,
            after_block=self._extension_state.block_count > 0,
            has_prior_answer=self._extension_state.has_prior_block_output,
        ):
            _retry_empty_completion(self._retry_state, cursor, self._print_fn)
            return REASON_RETRY, None
        cursor.commit_round()
        finished = await _finish_turn(
            cursor,
            self._extension_state,
            self._env.hook_manager,
            self._print_fn,
            self._env.nested,
        )
        return REASON_CONTINUE, finished

    async def _resume_deferred_requests(
        self,
    ) -> "tuple[str, AgentRunOutput | None]":
        cursor = self._cursor
        env = self._env
        if not await _has_resolved_deferred_requests(
            cursor,
            env.tool_confirmation,
            env.ui,
            env.hook_manager,
            env.approval_channel,
        ):
            # Approval pending out-of-band: the turn suspends (no
            # STOP/SESSION_END) and resumes when the approval arrives.
            return REASON_RESUME, (cursor.output, cursor.run_history)
        return REASON_RESUME, None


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
    send_history, unflatten_prefix = _prepare_send_history(agent, cursor.history)
    handler = create_event_stream_handler(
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
        result = await _call_agent(
            agent,
            cursor,
            handler,
            sandbox_deps,
            model,
            send_history=send_history,
            effective_ui=effective_ui,
        )
        await _record_round_result(
            result,
            cursor,
            agent,
            unflatten_prefix,
            effective_ui,
            effective_event_handler,
            started_at,
            reason,
        )
        return None
    except Exception as stream_exc:
        if _has_salvaged_stream_reply(stream_exc, cursor, partial_run):
            return None
        return _explain_usage_limit(stream_exc)


async def _record_round_result(
    result: "AgentRunResult[object]",
    cursor: TurnCursor,
    agent: "Agent[None, Any]",
    unflatten_prefix: "tuple[History, int] | None",
    effective_ui: AnyUI | None,
    effective_event_handler: StreamEventHandler | None,
    started_at: float,
    reason: str,
) -> None:
    """Write one round's result onto *cursor* and its usage and request logs."""
    # lazy: heavy third-party
    from pydantic_ai import AgentRunResultEvent, DeferredToolRequests

    cursor.output = result.output
    history = restore_unflattened_history(result.all_messages(), unflatten_prefix)
    apply_spoken_reply_output(cursor, agent)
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
    # After the sum, so a reader who has the turn's line can find the requests
    # that made it. The round's own messages are what it sent.
    first_request = cursor.requests
    record_round_requests(cursor, result.new_messages(), reason)
    # Linked to the request rows by index, which carry the tokens and the cache.
    trace_event(
        "round",
        reason=reason,
        first_request=first_request,
        requests=cursor.requests - first_request,
        model=result.response.model_name,
    )
    if effective_event_handler:
        await effective_event_handler(AgentRunResultEvent(result=result))


def _measure_turn_round_budget(cursor: TurnCursor, system_tokens: int):
    """Measure the compaction boundary budget ahead of one agent round."""
    return measure_round_budget(
        cursor.history,
        get_run_llm_limiter(),
        requests_before=cursor.requests,
        trigger_tokens=CFG.LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD,
        system_tokens=system_tokens,
        message_window=CFG.LLM_HISTORY_SUMMARIZATION_WINDOW,
        is_result_pending=cursor.results is not None,
        gap_seconds=(
            None
            if cursor.last_round_at is None
            else time.monotonic() - cursor.last_round_at
        ),
    )


def _attach_crash_metadata(
    raised: Exception, partial_run: PartialRunAccumulator, cursor: TurnCursor
) -> Exception:
    """Annotate an unhandled run exception with credential hints and crash history."""
    error = add_credential_hint(raised)
    if error is not raised and hasattr(raised, "zrb_history"):
        setattr(error, "zrb_history", getattr(raised, "zrb_history"))
    partial_run.error = str(error)
    setattr(error, "zrb_partial_run", partial_run)
    if not hasattr(error, "zrb_history"):
        setattr(
            error,
            "zrb_history",
            _resolve_crash_history(partial_run, cursor.run_history),
        )
    return error


def _has_salvaged_stream_reply(
    stream_exc: Exception, cursor: TurnCursor, partial_run: PartialRunAccumulator
) -> bool:
    """Salvage already-written prose when the model failed to match the output shape."""
    kept = reply_to_keep(stream_exc, partial_run.latest_history)
    if not kept:
        return False
    CFG.LOGGER.warning(
        "The model never answered in the expected shape; keeping the "
        f"{len(kept)} characters it wrote instead of failing the turn."
    )
    cursor.output = kept
    cursor.spoken = ""
    cursor.emotion = ""
    cursor.run_history = sanitize_history(partial_run.latest_history or [])
    return True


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


async def _call_agent(
    agent: "Agent[None, Any]",
    cursor: TurnCursor,
    handler: "EventStreamHandler[None]",
    sandbox_deps: "SandboxPolicy | None",
    model: "Model | None" = None,
    send_history: History | None = None,
    effective_ui: AnyUI | None = None,
) -> Any:
    """Call `agent.run()` outside the turn loop.

    Pyright workaround: inlined in the loop, `Agent.run`'s overloads are
    re-resolved on every narrowing pass.

    *model* is the paced wrapper the run spends its per-minute budget through;
    `None` leaves the agent's own model, which is what a mocked agent has.
    *send_history* overrides `cursor.history` only for the outbound provider
    request (for example, flattening undeclared `final_result` calls on a
    text-only turn without mutating the stored record).

    *effective_ui* is the UI whose queued messages join the run before each of
    its requests (`DeliverQueuedMessages`, which registers the run on it); the
    registration is cleared here once the run returns.
    """
    # lazy: heavy third-party
    from pydantic_ai import UsageLimits

    # lazy: heavy third-party — the recorder is a pydantic-ai capability.
    from zrb.llm.contracts.shared.request_snapshot import (
        RecordRequest,
        remember_request,
    )

    # lazy: heavy third-party — the hand-over is a pydantic-ai capability.
    from zrb.llm.engine.agent.run.queue_checkpoint import (
        DeliverQueuedMessages,
        set_active_run_context,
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
            capabilities=[recorder, DeliverQueuedMessages(effective_ui)],
        )
    finally:
        set_active_run_context(effective_ui, None)
        cursor.prefix_changes = recorder.prefix_changes
        if recorder.snapshot is not None:
            cursor.last_request = recorder.snapshot
            remember_request(recorder.snapshot)
