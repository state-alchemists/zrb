"""What a finished turn records, recovers from and presents."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.hook.turn_evidence import (
    has_turn_written_files,
    turn_changed_paths,
)
from zrb.llm.contracts.shared.agent_state import (
    AnyToolConfirmation,
    current_answer_presenter,
    get_current_agent_run_scope,
    get_current_ui,
)
from zrb.llm.contracts.shared.turn_trace import trace_event
from zrb.llm.contracts.shared.usage_log import (
    ContextComposition,
    RoundBudget,
    count_tool_calls,
    get_elapsed_ms,
    record_usage,
)
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME
from zrb.llm.engine.agent.run.deferred_calls import (
    process_deferred_requests,
    rebuild_for_denials,
)
from zrb.llm.engine.agent.run.error_classifier import classify_error_type
from zrb.llm.engine.agent.run.history_utils import (
    history_through_deferred_returns,
    history_without_trailing_response,
)
from zrb.llm.engine.agent.run.partial_run import PartialRunAccumulator
from zrb.llm.engine.agent.run.retry_loop import RetryState, handle_stream_error
from zrb.llm.engine.agent.run.session_extension import (
    ExtensionState,
    apply_turn_end_extension,
    resolve_extended_return,
)
from zrb.llm.engine.agent.run.turn_cursor import TurnCursor

if TYPE_CHECKING:

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.contracts.types import RunUsage
    from zrb.llm.engine.agent.run.typing_aliases import History, PrintFn
    from zrb.llm.presentation.ui.any_ui import AnyUI

    # What a run hands back: the model's output (typed by the agent's own
    # `output_type`, so unknowable here) and the history it produced.
    AgentRunOutput = tuple[Any, History]


def is_memory_due_for_turn() -> bool:
    """Whether a completed turn owes the memory log a line.

    Due on every completed turn while memory is on, whether or not the reviewer
    is: the line is written by a log-only hook, and switching off the per-turn
    small-model call must not also stop recording what the day held. The reviewer
    reads the same flag, and its own switch decides whether it joins.
    """
    return bool(CFG.LLM_MEMORY_ENABLED)


def _record_run_usage(
    model_name: str | None,
    usage: "RunUsage",
    effective_ui: "AnyUI | None",
    started_at: float,
    new_messages: History | None = None,
    composition: "ContextComposition | None" = None,
    turn: str = "",
    budget: "RoundBudget | None" = None,
    pending_call_ids: Collection[str] = (),
) -> None:
    """Write one usage-log line for the round that just finished.

    *new_messages* are this round's own messages, where each tool call and its
    result already sit, so the per-tool counts cost one pass at the end of the
    round instead of a hook on every call. The call that carries the answer is
    `OUTPUT_TOOL_NAME`, not a tool the model reached for, and is left out.

    *composition* is where this request's input went. Only the round that sends
    the prepared request has one; the others omit it rather than repeat it.

    *turn* is the id every round of one turn shares, so the per-request rows
    written underneath this line can be read against the sum it carries.

    *budget* is what the compaction trigger would have seen at this round's
    boundary (`round_budget`). It is written and not acted on: a rule that
    re-checks the trigger inside a running turn has to be decided on these rows.

    *pending_call_ids* are the calls this round left waiting on purpose, so the
    counter does not report them as failures: an approval the user has yet to
    give, a call deferred to another process. Every other call without a result
    is one — a name that does not exist, above all, which the provider answers
    with no tool return at all.

    The session name is the UI's, because that is where a conversation's
    identity lives; a headless run records an empty one and `/usage` still sees
    its tokens in the day and week windows.
    """
    session = ""
    if effective_ui is not None:
        session = effective_ui.session.conversation_session_name or ""
    measured = isinstance(new_messages, list)
    calls, errors = count_tool_calls(
        new_messages if measured else [],
        output_tool_name=OUTPUT_TOOL_NAME,
        pending_call_ids=pending_call_ids,
    )
    record_usage(
        usage,
        model=model_name if isinstance(model_name, str) else "",
        session=session,
        duration_ms=get_elapsed_ms(started_at),
        # None, not {}, when the messages were not measurable: no per-tool
        # detail means "unknown", and the provider's own count is what is left.
        tool_counts=calls if measured else None,
        tool_errors=errors,
        context=composition,
        turn=turn,
        budget=budget,
    )


async def _recover_from_stream_error(
    stream_error: Exception,
    retry_state: RetryState,
    cursor: TurnCursor,
    partial_run: PartialRunAccumulator,
    print_fn: PrintFn,
    effective_hook_manager: HookManager,
) -> None:
    """Prepare `cursor` for a retry, or raise when the error is unrecoverable."""
    # Read before the commit below clears the results: the committed turn
    # holds the approved tool's return and must stay unprunable.
    min_turns = cursor.prune_floor
    _commit_executed_deferred_results(cursor, partial_run)
    outcome = await handle_stream_error(
        retry_state,
        stream_error,
        cursor.history,
        cursor.message,
        cursor.run_history,
        print_fn,
        min_turns=min_turns,
    )
    if not outcome.should_retry:
        # Observe-only; guarded so a hook cannot mask the original exception.
        try:
            await effective_hook_manager.execute_hooks(
                HookEvent.STOP_FAILURE,
                {"error": str(stream_error), "history": cursor.run_history},
                error=str(stream_error),
                error_type=classify_error_type(stream_error),
            )
        except Exception:
            CFG.LOGGER.debug("StopFailure hook raised", exc_info=True)
        raise stream_error
    if outcome.new_history is not None:
        cursor.history = outcome.new_history
    cursor.message = outcome.new_message
    if outcome.clear_results:
        cursor.results = None


async def _has_resolved_deferred_requests(
    cursor: TurnCursor,
    effective_tool_confirmation: AnyToolConfirmation,
    effective_ui: AnyUI | None,
    effective_hook_manager: HookManager,
    effective_approval_channel: "AnyApprovalChannel | None",
) -> bool:
    """Run the turn's deferred tool calls and set up the next round.

    Returns False when approval is pending out-of-band, which suspends the
    turn rather than ending it.
    """
    # Before `carry_forward` makes this tool call look like prior history.
    cursor.commit_round()
    CFG.LOGGER.debug("Got DeferredToolRequests, calling process_deferred_requests")
    # Past the setup guards the UI is always resolved.
    if effective_ui is None:
        raise RuntimeError(
            "a deferred tool call reached the resolver with no UI to ask through"
        )
    cursor.results = await process_deferred_requests(
        cursor.output,
        effective_tool_confirmation,
        effective_ui,
        effective_hook_manager,
        effective_approval_channel,
    )
    CFG.LOGGER.debug(f"process_deferred_requests returned: {cursor.results}")
    if cursor.results is None:
        return False

    cursor.results = rebuild_for_denials(cursor.results)
    cursor.message = None
    # Every resolved call has an approval entry, so run_history feeds the next
    # iteration as-is; history processors already ran in _prepare_history.
    cursor.carry_forward()
    CFG.LOGGER.debug("Continuing to next iteration with current_results")
    return True


def _retry_empty_completion(
    retry_state: RetryState, cursor: TurnCursor, print_fn: PrintFn
) -> None:
    """Drop the empty turn so the next round regenerates it, or give up."""
    if (
        retry_state.empty_completion_retry_count
        >= retry_state.max_empty_completion_retries
    ):
        raise RuntimeError(
            "Model returned an empty response "
            f"{retry_state.empty_completion_retry_count + 1} times. The "
            "provider may be overloaded, or the conversation may exceed "
            "the model's context window."
        )
    retry_state.empty_completion_retry_count += 1
    print_fn(
        "\n[SYSTEM] Model returned an empty response — retrying "
        f"(attempt {retry_state.empty_completion_retry_count}/"
        f"{retry_state.max_empty_completion_retries})..."
    )
    CFG.LOGGER.debug(
        f"Empty completion (output={cursor.output!r}); "
        "dropping the empty turn and regenerating"
    )
    history_before = len(cursor.run_history)
    cursor.run_history = history_without_trailing_response(cursor.run_history)
    trace_event(
        "retry",
        strategy="empty_completion",
        attempt=retry_state.empty_completion_retry_count,
        history_before=history_before,
        history_after=len(cursor.run_history),
    )
    cursor.commit_round()
    cursor.carry_forward()
    cursor.message = None
    cursor.results = None
    cursor.output = None


async def _finish_turn(
    cursor: TurnCursor,
    extension_state: ExtensionState,
    effective_hook_manager: HookManager,
    print_fn: PrintFn,
    nested_run: bool = False,
) -> AgentRunOutput | None:
    """Fire STOP and settle the turn, or set up the round a hook asked for.

    A blocking STOP hook re-runs the agent with its reason; a systemMessage
    hook runs one more turn. Manual interrupts never reach here (the TUI fires
    its own Stop). Returns `(output, history)`, or `None` for another round.
    """
    # Before the hooks: they run inside the run, so a slow Stop judge would
    # otherwise hold the answer off the screen until it finished.
    answer_presented = _can_present_answer(cursor, nested_run, extension_state)
    _present_answer(cursor, nested_run, extension_state)
    stop_results = await effective_hook_manager.execute_hooks(
        HookEvent.STOP,
        _create_stop_payload(cursor, nested_run, answer_presented=answer_presented),
        stop_hook_active=extension_state.block_count > 0,
        last_assistant_message=(
            cursor.output if isinstance(cursor.output, str) else None
        ),
    )
    stop_outcome = apply_turn_end_extension(
        stop_results,
        extension_state,
        cursor.output,
        cursor.run_history,
        print_fn,
    )
    if stop_outcome.should_continue:
        cursor.message = stop_outcome.new_message
        cursor.history = stop_outcome.new_history or cursor.history
        cursor.output = None
        cursor.results = None
        return None
    return resolve_extended_return(extension_state, cursor.output, cursor.run_history)


def _resolve_crash_history(
    partial_run: PartialRunAccumulator, run_history: History
) -> History:
    """The best history to attach to an unhandled run exception.

    `run_history` only updates when `agent.run()` returns; the live
    `ctx.messages` covers the whole turn, dangling tool call included (the
    caller closes it via `close_dangling_tool_calls`).
    """
    if partial_run.latest_history is not None:
        return list(partial_run.latest_history)
    return run_history


def _commit_executed_deferred_results(
    cursor: TurnCursor, partial_run: PartialRunAccumulator
) -> None:
    """Commit a resumed round through its tool returns and drop the results.

    pydantic-ai runs approved tools before the model call that failed, so
    resending the results would run them again.
    """
    if cursor.results is None or partial_run.latest_history is None:
        return
    executed = history_through_deferred_returns(
        partial_run.latest_history, cursor.results
    )
    if executed is None:
        return
    cursor.run_history = executed
    cursor.commit_round()
    cursor.carry_forward()
    cursor.results = None


def _can_present_answer(
    cursor: TurnCursor, nested_run: bool, extension_state: ExtensionState
) -> bool:
    """Whether `_present_answer` will draw *cursor*'s answer to a live surface."""
    if nested_run:
        return False
    if extension_state.answer_captured and not extension_state.return_extended:
        return False
    if current_answer_presenter.get() is None:
        return False
    answer = cursor.output
    return isinstance(answer, str) and bool(answer.strip())


def _present_answer(
    cursor: TurnCursor, nested_run: bool, extension_state: ExtensionState
) -> None:
    """Draw the turn's answer now, before its Stop hooks read it.

    The presenter is bound by the UI running the turn (`turn_execution.py`),
    so an engine run with no surface — a CLI one-shot, a test — draws nothing.
    A nested run draws nothing either: its answer belongs to the delegating
    tool, which decides what the surface sees.

    A continuation a non-replacing extension asked for is not the answer: the
    extension froze the earlier output and `resolve_extended_return` will
    return it. Presenting the continuation would leave its acknowledgement as
    the last thing drawn and as `last_output`. A blocking or replacing
    extension does return the continuation, so that one is presented.
    """
    if not _can_present_answer(cursor, nested_run, extension_state):
        return
    presenter = current_answer_presenter.get()
    if presenter is not None:
        presenter(cursor.output)


def _has_queued_message() -> bool:
    """Whether a message is queued and no turn has read it yet.

    A turn that ends with the user's words still queued is waiting, not
    unfinished: the next turn reads them, so a judge asked to rule on this one
    would rule on an answer already superseded. A run with no UI has no queue.
    """
    ui = get_current_ui()
    if ui is None:
        return False
    return ui.input.has_queued_message()


def _create_stop_payload(
    cursor: TurnCursor, nested_run: bool, *, answer_presented: bool = False
) -> dict[str, object]:
    return {
        # The answer as a reader that is not the screen gets it: a structured
        # reply is the `final_result` call it was sent as, a text turn its
        # text. The rendered quote and rule belong to the screen alone.
        "output": cursor.answer or cursor.output,
        "answer_presented": answer_presented,
        # The voice turn's fields; absent on a plain text turn.
        "spoken": cursor.spoken,
        "emotion": cursor.emotion,
        "spoken_from_body": cursor.spoken_from_body,
        "history": cursor.run_history,
        "turn": cursor.accumulated,
        "wrote_files": has_turn_written_files(cursor.accumulated),
        "changed_paths": turn_changed_paths(cursor.accumulated),
        "run_scope": get_current_agent_run_scope(),
        "turn_id": cursor.turn_id,
        # The turn's last request and its answer, for a judge or reviewer to
        # fork from the provider's cache (ADR-0042). `None` when no request was
        # answered.
        "last_request": cursor.last_request,
        "turn_started_at": cursor.started_at.isoformat(),
        # Read where the turn ends: the memory reviewer's hook is asynchronous,
        # so a Stop at 23:59 reviewed at 00:01 would otherwise file the turn
        # under the next day.
        "turn_ended_at": datetime.now().astimezone().isoformat(),
        "nested_run": nested_run,
        "memory_due": is_memory_due_for_turn(),
        # Read where the UI is still in context: the finish gate runs in a pool
        # thread whose context carries no UI on purpose.
        "queued_message": _has_queued_message(),
    }
