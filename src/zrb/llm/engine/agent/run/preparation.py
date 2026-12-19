"""History preparation and pacing: the request a run is about to send."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.config.model_resolver import resolve_configured_multimodal_model
from zrb.llm.contracts.shared.message import ensure_alternating_roles
from zrb.llm.contracts.shared.usage_log import (
    ContextComposition,
)
from zrb.llm.engine.agent.run.hook_result_extractor import (
    extract_additional_context,
    extract_block_decision,
)

if TYPE_CHECKING:

    from pydantic_ai import Agent
    from pydantic_ai.messages import UserContent
    from pydantic_ai.models import Model

    from zrb.llm.engine.agent.run.typing_aliases import (
        History,
        PrintFn,
        PromptMessage,
    )

    # What a run hands back: the model's output (typed by the agent's own
    # `output_type`, so unknowable here) and the history it produced.
    AgentRunOutput = tuple[Any, History]


@dataclass
class _PreparedRequest:
    """One turn's history, and the sizes each stage measured on the way here.

    Carried between the four stages so none of them has to walk the history
    again to learn what the stage before it already knew. `tokens` is the
    history as it will be sent; `reserved_tokens` is what the system prompt
    costs; `message_tokens` is the user's own message.
    """

    history: History
    reserved_tokens: int = 0
    # Room the fit holds for the round-cost note, kept apart from what the system
    # prompt costs: the note is not part of the prompt a reader is shown, and
    # reporting its 64 tokens as prompt would misprice every resumed turn's
    # composition and round budget.
    note_reserve_tokens: int = 0
    before_tokens: int = 0
    before_messages: int = 0
    stage_tokens: int = 0
    stage_messages: int = 0
    tokens: int = 0
    message_tokens: int = 0
    has_processors: bool = False

    @property
    def fit_reserve_tokens(self) -> int:
        """What the window must keep clear: the prompt, and the note's room."""
        return self.reserved_tokens + self.note_reserve_tokens

    @property
    def composition(self) -> "ContextComposition":
        """Where this request's input went, as the counter measured it."""
        return ContextComposition(
            prompt_tokens=self.reserved_tokens,
            history_tokens=self.tokens,
            message_tokens=self.message_tokens,
        )


async def _prepare_history(
    agent: "Agent[None, Any]",
    message_history: History,
    prompt_content: PromptMessage,
    limiter: LLMLimiter,
    system_prompt: str,
    print_fn: PrintFn,
    effective_hook_manager: HookManager,
    typed_prompt: str = "",
) -> "_PreparedRequest":
    """Everything between the typed message and the request the model is handed.

    Four stages, one per reason to change: reserve what the system prompt costs,
    let the history processors compact it, fit what survived into the window, and
    measure the request the first round will send. The fit runs a second time
    after the POST_COMPACT hooks, because theirs is the one stage that can add to
    the history after it has been fitted. Nothing is paced here: the per-minute
    budget is spent per request, by `PacedModel` at the model boundary, so a
    turn's tool rounds are counted too. What this hands that wrapper is the
    first request's size, already counted.
    """
    prepared = _PreparedRequest(history=message_history)
    # Counted before the processors so the summarizer's threshold includes it.
    prepared.reserved_tokens = (
        limiter.count_tokens(system_prompt) if system_prompt else 0
    )
    # The round-cost note rides after this fit, so the fit holds room for the one
    # request that can carry a note and still be fitted: the first send of a turn
    # resumed past the threshold. Held apart from the system prompt above, which
    # is what the composition and the round budget report.
    prepared.note_reserve_tokens = _round_meter_reserve(
        message_history, prompt_content, agent
    )
    CFG.LOGGER.debug(f"System prompt reserved tokens: {prepared.reserved_tokens}")
    await _compact_history(
        prepared, agent, limiter, typed_prompt, effective_hook_manager
    )
    _fit_history_to_window(prepared, agent, limiter, prompt_content, print_fn)
    hook_context = await _announce_compaction(
        prepared, typed_prompt, effective_hook_manager
    )
    if hook_context:
        _fit_hook_context(
            prepared, agent, limiter, prompt_content, hook_context, print_fn
        )
    _measure_request(prepared, limiter, prompt_content)
    return prepared


async def _compact_history(
    prepared: "_PreparedRequest",
    agent: "Agent[None, Any]",
    limiter: LLMLimiter,
    typed_prompt: str,
    hook_manager: HookManager,
) -> None:
    """Run the history processors, and the PRE_COMPACT hooks around them."""
    history_processors = list(getattr(agent, "zrb_history_processors", None) or [])
    prepared.has_processors = bool(history_processors)
    prepared.before_tokens = limiter.count_tokens(prepared.history)
    prepared.before_messages = len(prepared.history)

    precompact_results = await hook_manager.execute_hooks(
        HookEvent.PRE_COMPACT,
        {
            "history": prepared.history,
            # The turn that caused this, as the user typed it. It joins the history
            # only after the event, so a hook recording what was asked has nowhere
            # else to read it from -- and `prompt_content` is not the same value:
            # a fallback model may have described an attachment into it.
            "prompt": typed_prompt,
            "token_count": prepared.before_tokens,
            "message_count": prepared.before_messages,
            "has_history_processors": prepared.has_processors,
        },
        trigger="auto",
    )
    precompact_context = extract_additional_context(precompact_results)
    if precompact_context:
        prepared.history = _prepend_system_context(prepared.history, precompact_context)

    # A blocking PreCompact skips summarization; the force-prune below still
    # runs, since an over-limit request cannot be sent regardless.
    precompact_block = extract_block_decision(precompact_results)
    if precompact_block.blocked:
        CFG.LOGGER.debug(
            f"PRE_COMPACT hook blocked compaction: {precompact_block.reason}"
        )
    else:
        for processor in history_processors:
            prepared.history = await processor(
                prepared.history, prepared.reserved_tokens
            )

    prepared.history = ensure_alternating_roles(prepared.history)
    # Taken after a PreCompact hook's context joins the history, which is not history
    # that was replaced: counting it as one would hide a dropped message behind it.
    prepared.stage_tokens = limiter.count_tokens(prepared.history)
    prepared.stage_messages = len(prepared.history)
    prepared.tokens = prepared.stage_tokens


def _fit_history_to_window(
    prepared: "_PreparedRequest",
    agent: "Agent[None, Any]",
    limiter: LLMLimiter,
    prompt_content: PromptMessage,
    print_fn: PrintFn,
) -> None:
    """Force-prune a history over the limit, then trim whole turns until it fits."""
    model = getattr(agent, "model", None)
    effective_limit = max(
        0, limiter.get_effective_context_window(model) - prepared.fit_reserve_tokens
    )
    # Before the event, so the counts describe the history that is sent. The post-compact
    # hook's own context is prepended after this, so the prune cannot drop it.
    if prepared.tokens > effective_limit:
        print_fn(
            f"\n[SYSTEM] History too large ({prepared.tokens} tokens) after summarization. Force pruning..."
        )
        safe_history: History = []
        if (
            prepared.history
            and limiter.count_tokens(prepared.history[-1]) < effective_limit
        ):
            safe_history = [prepared.history[-1]]
        prepared.history = safe_history
        prepared.tokens = limiter.count_tokens(prepared.history)

    fitted = limiter.fit_context_window(
        prepared.history, prompt_content, prepared.fit_reserve_tokens, model=model
    )
    if len(fitted) != len(prepared.history):
        prepared.history = fitted
        prepared.tokens = limiter.count_tokens(prepared.history)


async def _announce_compaction(
    prepared: "_PreparedRequest",
    typed_prompt: str,
    hook_manager: HookManager,
) -> str:
    """Tell the POST_COMPACT hooks what the fit kept, and take their context.

    Answers with the context a hook added, `""` when none did: that is the one
    addition the fit has already run past. It is deliberately *not* prepended
    here — the caller fits the history around its cost first, so that a trim
    cannot take the context apart along with the oldest turns.
    """
    postcompact_results = await hook_manager.execute_hooks(
        HookEvent.POST_COMPACT,
        {
            "history": prepared.history,
            "prompt": typed_prompt,
            "token_count": prepared.tokens,
            "message_count": len(prepared.history),
            # Both events fire on every turn, so a hook that records compactions has to
            # be told whether this turn replaced anything. These are the input to this
            # stage, and the counts above are what survived it.
            "before_token_count": prepared.stage_tokens,
            "before_message_count": prepared.stage_messages,
            # Fewer messages counts as a compaction even when the token total is not
            # smaller: a processor can replace many turns with one long one.
            "compacted": len(prepared.history) < prepared.stage_messages
            or prepared.tokens < prepared.stage_tokens,
            "has_history_processors": prepared.has_processors,
        },
        trigger="auto",
    )
    return extract_additional_context(postcompact_results) or ""


def _fit_hook_context(
    prepared: "_PreparedRequest",
    agent: "Agent[None, Any]",
    limiter: LLMLimiter,
    prompt_content: PromptMessage,
    context: str,
    print_fn: PrintFn,
) -> None:
    """Fit the history around a POST_COMPACT hook's context, never through it.

    The fit runs before the hooks, so their context is the one part of the request
    no fit has seen, and a hook that injects more than the fit left would put the
    request over the window -- which a provider refuses outright rather than trims.
    Fitting the combined history would trim whole turns off the front, and the
    context is the first of them: the hook's work would be silently gone. So its
    cost is reserved while the history is trimmed, and it is prepended afterwards,
    where no trim can reach it.
    """
    if _has_leading_system_context(prepared.history, context):
        # Persisted by an earlier turn, so it is part of the history the fit already
        # measured and `_prepend_system_context` would not add it again: reserving
        # its cost here would count it twice.
        return
    model = getattr(agent, "model", None)
    context_tokens = limiter.count_content_tokens(context)
    fitted = limiter.fit_context_window(
        prepared.history,
        prompt_content,
        prepared.fit_reserve_tokens + context_tokens,
        model=model,
    )
    if not fitted and not _can_send_context_alone(
        limiter, prompt_content, prepared.fit_reserve_tokens, context, model
    ):
        # Nothing survives beside the context and the context does not fit on its
        # own either. Saying so is the point: a request that cannot be sent helps
        # nobody, and neither does one that quietly lost what a hook injected.
        print_fn(
            f"\n[SYSTEM] POST_COMPACT hook context dropped: {context_tokens} tokens"
            " do not fit beside the prompt."
        )
        prepared.history = limiter.fit_context_window(
            prepared.history, prompt_content, prepared.fit_reserve_tokens, model=model
        )
        prepared.tokens = limiter.count_tokens(prepared.history)
        return
    prepared.history = _prepend_system_context(fitted, context)
    # The context's own tokens are added rather than measured off the combined
    # history: `count_tokens` prefers a provider usage anchor, which describes a
    # request that did not carry this context, so measuring would leave the
    # context uncounted for pacing and in `/usage`.
    prepared.tokens = limiter.count_tokens(fitted) + context_tokens


def _can_send_context_alone(
    limiter: LLMLimiter,
    prompt_content: PromptMessage,
    reserved_tokens: int,
    context: str,
    model: object,
) -> bool:
    """Whether a hook's context fits beside the new message with no history at all.

    Asked as a one-message history of its own, because `fit_context_window`
    returns an empty history unchanged: on a first turn there is nothing to trim,
    so an empty result says nothing about whether the context would have fitted.
    """
    probe = _prepend_system_context([], context)
    fitted = limiter.fit_context_window(
        probe, prompt_content, reserved_tokens, model=model
    )
    return bool(fitted)


def _measure_request(
    prepared: "_PreparedRequest",
    limiter: LLMLimiter,
    prompt_content: PromptMessage,
) -> None:
    """Count the message the turn's first request will carry.

    The pacing itself belongs to `PacedModel`, which spends one budget entry per
    request — a turn's tool rounds included — and is handed
    `prepared.tokens + prepared.message_tokens` for the first one. A request
    with no prompt text is measured as the history alone rather than skipped:
    it is still a request, so it is still paced.
    """
    if not prompt_content:
        return
    prepared.message_tokens = limiter.count_tokens(prompt_content)


def _paced_model(
    prepared: "_PreparedRequest",
    agent: "Agent[None, Any]",
    limiter: LLMLimiter,
    print_fn: Callable[..., object],
) -> "Model | None":
    """The run's model behind the round meter and `PacedModel`, or None.

    Every request this turn makes goes through both, the tool rounds included:
    the meter rides a note on the requests after the turn has proved long
    (`round_meter`), and the per-minute budget is spent per request rather than
    per turn. The meter is the outer wrapper, so the later requests are paced at
    the size they are sent at. The first request is credited with the size the
    fit measured, which is the history and the message — plus the room the fit
    held back for a note, because a resumed turn's first send carries one. An
    agent without a real model — a mock, or one still named by string — makes no
    request either could work on.
    """
    # lazy: heavy third-party
    from pydantic_ai.models import Model

    from zrb.llm.engine.agent.run.paced_model import PacedModel
    from zrb.llm.engine.agent.run.round_meter import RoundMeterModel

    model = getattr(agent, "model", None)
    if not isinstance(model, Model):
        return None
    return RoundMeterModel(
        PacedModel(
            model,
            limiter,
            print_fn,
            estimated_tokens=(
                prepared.tokens + prepared.message_tokens + prepared.note_reserve_tokens
            ),
        ),
        limiter,
        CFG.LLM_ROUND_METER_AFTER_REQUESTS,
    )


def _round_meter_reserve(
    history: History, prompt_content: PromptMessage, agent: "Agent[None, Any]"
) -> int:
    """Tokens the fit keeps back for the note this first request may carry."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.run.round_meter import reserve_note_tokens

    return reserve_note_tokens(
        history,
        prompt_content,
        getattr(agent, "model", None),
        CFG.LLM_ROUND_METER_AFTER_REQUESTS,
    )


def _has_leading_system_context(history: History, content: str) -> bool:
    """Whether `history[0]` already holds a `SystemPromptPart` with *content*."""
    if not history:
        return False
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest, SystemPromptPart

    first = history[0]
    if not isinstance(first, ModelRequest):
        return False
    return any(
        isinstance(part, SystemPromptPart) and part.content == content
        for part in first.parts
    )


def _prepend_system_context(history: History, content: str) -> History:
    """Return `history` with a system-prompt request carrying `content` in front.

    The history this returns is what the turn persists, so a hook that answers
    with the same context every turn would stack a copy per turn; a context the
    history already opens with is left as it is.
    """
    if _has_leading_system_context(history, content):
        return history
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest, SystemPromptPart

    return [ModelRequest(parts=[SystemPromptPart(content=content)]), *history]


async def _apply_multimodal_fallback(
    prompt_content: PromptMessage,
    agent: "Agent[None, Any]",
    print_fn: PrintFn,
) -> PromptMessage:
    """Replace binaries the main model can't consume with text descriptions.

    Uses the multimodal model when configured; otherwise unsupported
    attachments are dropped with a warning.
    """
    # lazy: transitively heavy — multimodal_describe loads pydantic_ai, pdfplumber, prompt_toolkit
    from zrb.llm.capabilities.tool.multimodal_describe import (
        replace_unsupported_attachments,
    )

    main_model = getattr(agent, "model", None)
    return await replace_unsupported_attachments(
        cast("str | list[UserContent] | None", prompt_content),
        main_model=main_model,
        multimodal_model=resolve_configured_multimodal_model(),
        print_fn=print_fn,
    )
