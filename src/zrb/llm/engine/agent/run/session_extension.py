"""STOP-hook extension semantics for ``run_agent``.

Hooks can request a continuation by blocking or by returning ``systemMessage``;
caps prevent either path from looping indefinitely."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.engine.agent.run.history_utils import is_empty_completion
from zrb.llm.engine.agent.run.hook_result_extractor import (
    BlockDecision,
    extract_block_decision,
    extract_continue_decision,
    extract_replace_response,
    extract_system_message,
)

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.execution.executor import HookExecutionResult
    from zrb.llm.engine.agent.run.typing_aliases import History, PrintFn, PromptMessage

# After this many consecutive Stop-hook blocks without the turn ending, the stop
# is allowed, so a misbehaving hook cannot loop the agent forever (mirrors
# Claude Code's CLAUDE_CODE_STOP_HOOK_BLOCK_CAP).
STOP_HOOK_BLOCK_CAP = 8
# The same backstop for the systemMessage extension, which re-runs the turn on
# every STOP and so needs its own ceiling.
STOP_HOOK_SYSTEM_MESSAGE_CAP = 8


@dataclass
class ExtensionState:
    """Tracks whether the turn was extended and what to return.

    `answer_output` and `answer_history` hold the pair to return when the
    latest extension did not replace the response, and `answer_captured` says
    whether they hold a frozen answer: a `None` output is a legitimate answer
    for a nullable output type, so `None` cannot mean "not captured yet". A
    block clears the pair; a replacing extension records its output; the first
    side-effect extension freezes the pair and later ones keep it, so a second
    side-effect run cannot overwrite the answer with its own acknowledgement.
    """

    extended: bool = False
    return_extended: bool = False
    answer_output: Any = None
    answer_history: History | None = None
    answer_captured: bool = False
    # Last non-empty answer before a blocking Stop hook, preserved when a
    # delta-only continuation settles a tool call and stops with empty text.
    prior_block_output: object = None
    has_prior_block_output: bool = False
    block_count: int = 0
    system_message_count: int = 0

    def clear_frozen_answer(self) -> None:
        self.answer_output = None
        self.answer_history = None
        self.answer_captured = False

    def clear_prior_block_output(self) -> None:
        self.prior_block_output = None
        self.has_prior_block_output = False

    def record_prior_block_output(self, output: object) -> None:
        if output is not None and not is_empty_completion(output):
            self.prior_block_output = output
            self.has_prior_block_output = True

    def freeze_answer(self, output: object, history: History) -> None:
        self.answer_output = output
        self.answer_history = history
        self.answer_captured = True


@dataclass
class ExtensionOutcome:
    """Result of evaluating STOP hook results.

    `should_continue=True` means the loop should iterate again with
    `(new_message, new_history)` as the next user prompt + history. `blocked`
    distinguishes a Claude block-to-continue from a systemMessage extension.
    """

    should_continue: bool
    new_message: PromptMessage = None
    new_history: History | None = None
    blocked: bool = False


def apply_turn_end_extension(
    stop_results: list[HookExecutionResult],
    state: ExtensionState,
    result_output: Any,
    run_history: History,
    print_fn: PrintFn,
) -> ExtensionOutcome:
    """Inspect STOP hook results and decide whether to extend the turn."""
    # `continue: false` is an explicit "stop all processing" request. It
    # overrides any block-to-continue or systemMessage extension: the turn ends
    # now and stopReason is shown to the user.
    cont = extract_continue_decision(stop_results)
    if cont.stop:
        if cont.reason:
            print_fn(f"\n[SYSTEM] {cont.reason}\n")
        return ExtensionOutcome(should_continue=False)
    block = extract_block_decision(stop_results)
    if block.blocked:
        return _extend_on_block(block, state, result_output, run_history, print_fn)
    return _extend_on_system_message(
        stop_results, state, result_output, run_history, print_fn
    )


def resolve_extended_return(
    state: ExtensionState,
    result_output: Any,
    run_history: History,
) -> tuple[Any, History]:
    """Pick (output, history) to return based on the last extension.

    No extension returns the current pair. A replacing extension (a block or
    `replace_response=True`) returns it too — falling back to the pre-block
    answer when a block continuation finished with empty text after settling
    its work. A non-replacing extension returns the pair frozen when it
    started, so a continuation accepted before it is not discarded; a frozen
    `None` is a real output and is returned as such.
    """
    if not state.extended:
        return result_output, run_history
    if state.return_extended:
        CFG.LOGGER.debug("Returning extended response (replace_response=True)")
        return _effective_block_output(state, result_output), run_history
    CFG.LOGGER.debug("Returning frozen response (replace_response=False)")
    return state.answer_output, state.answer_history or []


def _effective_block_output(state: ExtensionState, result_output: object) -> object:
    """Keep the pre-block answer when a block continuation ended with blank text."""
    if state.has_prior_block_output and is_empty_completion(result_output):
        return state.prior_block_output
    return result_output


def _extend_on_block(
    block: BlockDecision,
    state: ExtensionState,
    result_output: object,
    run_history: History,
    print_fn: PrintFn,
) -> ExtensionOutcome:
    """Claude-style block-to-continue: the hook's reason is the next prompt."""
    if state.block_count >= STOP_HOOK_BLOCK_CAP:
        CFG.LOGGER.warning(
            "Stop hook blocked %d times in a row; allowing the turn to end.",
            STOP_HOOK_BLOCK_CAP,
        )
        return ExtensionOutcome(should_continue=False)
    message = block.reason or "Please continue."
    if block.additional_context:
        message = f"{message}\n\n{block.additional_context}"
    state.extended = True
    # The continuation is what the hook forced, so it is the answer returned,
    # and it supersedes any answer an earlier extension froze — while keeping
    # the pre-block answer in reserve if the continuation finishes silently.
    state.return_extended = True
    state.record_prior_block_output(result_output)
    state.clear_frozen_answer()
    state.block_count += 1
    print_fn(f"\n[SYSTEM] {message}\n")
    return ExtensionOutcome(
        should_continue=True,
        new_message=message,
        new_history=run_history,
        blocked=True,
    )


def _extend_on_system_message(
    stop_results: list[HookExecutionResult],
    state: ExtensionState,
    result_output: object,
    run_history: History,
    print_fn: PrintFn,
) -> ExtensionOutcome:
    """systemMessage extension (memory review, summarization, ...)."""
    message = extract_system_message(stop_results)
    if not message:
        return ExtensionOutcome(should_continue=False)
    if state.system_message_count >= STOP_HOOK_SYSTEM_MESSAGE_CAP:
        CFG.LOGGER.warning(
            "Stop hook returned a systemMessage %d times in a row; allowing the "
            "turn to end.",
            STOP_HOOK_SYSTEM_MESSAGE_CAP,
        )
        return ExtensionOutcome(should_continue=False)
    state.system_message_count += 1

    replace_response = extract_replace_response(stop_results)
    CFG.LOGGER.debug(
        f"STOP hook returned systemMessage, continuing turn: {message[:100]}..."
    )
    CFG.LOGGER.debug(f"STOP hook replace_response={replace_response}")
    state.extended = True
    was_returning_extended = state.return_extended
    state.return_extended = replace_response
    if replace_response:
        # `result_output` is the answer this replacement supersedes; the first
        # side-effect extension after the continuation freezes its result.
        state.clear_frozen_answer()
        state.clear_prior_block_output()
    elif not state.answer_captured:
        # Freezes `None` too, since a nullable output can legitimately be
        # `None`. Later side-effect runs must not refresh the pair.
        effective_output = (
            _effective_block_output(state, result_output)
            if was_returning_extended
            else result_output
        )
        state.freeze_answer(effective_output, run_history)
    print_fn(f"\n[SYSTEM] {message}\n")
    return ExtensionOutcome(
        should_continue=True,
        new_message=message,
        new_history=run_history,
    )
