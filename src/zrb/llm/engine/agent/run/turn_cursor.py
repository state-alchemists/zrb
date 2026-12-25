"""State threaded through the agent run loop.

``commit_round`` and ``carry_forward`` centralize the transitions that protect
multi-round history; other fields are mutated directly by the loop."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, is_dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from zrb.llm.contracts.shared.agent_state import get_current_turn_id
from zrb.llm.engine.agent.run.history_utils import TurnPruneFloor

if TYPE_CHECKING:
    from pydantic_ai import DeferredToolResults

    from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot
    from zrb.llm.contracts.shared.usage_log import ContextComposition, RoundBudget
    from zrb.llm.engine.agent.run.typing_aliases import History, PromptMessage


@dataclass
class TurnCursor:
    history: History
    message: PromptMessage = None
    results: "DeferredToolResults | None" = None
    # Runtime-chosen `output_type` result.
    output: Any = None
    # Non-screen answer (e.g. structured output tool call); falls back to `output`.
    answer: str = ""
    # Voice reply fields (`spoken is None` marks a plain-text turn).
    spoken: str | None = None
    emotion: str = ""
    # True when `spoken` was sliced from streamed prose rather than a structured field.
    spoken_from_body: bool = False
    run_history: History = field(default_factory=list)
    # Whole logical turn's new messages, appended per `commit_round`.
    accumulated: History = field(default_factory=list)
    round_baseline: int = field(default=0, repr=False)
    # Parts already on `history[-1]` at `begin_round`. Alternating-roles repair
    # (`ensure_alternating_roles`) can fold this round's prompt into that
    # request; counting what was there first is how `commit_round` lifts only
    # the new parts into `accumulated`.
    round_tail_parts: int = field(default=0, repr=False)
    # Unique per-turn id shared across Stop-hook continuations (Stop payload `turn_id`).
    # The run binds it up front (`RunScope.turn_id`), so what fires before the
    # first round already carries the id.
    turn_id: str = field(
        default_factory=lambda: get_current_turn_id() or uuid.uuid4().hex
    )
    # Turn start timestamp carried into the Stop payload (`turn_started_at`).
    started_at: datetime = field(default_factory=lambda: datetime.now().astimezone())
    # Last answered request snapshot for cache-sharing side-agent forks (ADR-0042).
    last_request: "RequestSnapshot | None" = field(default=None, repr=False)
    # Count of request rows already written in this turn (`request_log`).
    requests: int = field(default=0, repr=False)
    # What each request of the last round changed in its conversation's prompt,
    # in order; consumed by the round's request rows (`prefix_change`).
    prefix_changes: "list[dict[str, object] | None]" = field(
        default_factory=list, repr=False
    )
    # Opening request token composition; consumed once on the first recorded round.
    composition: "ContextComposition | None" = field(default=None, repr=False)

    def take_composition(self) -> "ContextComposition | None":
        """Return and clear the opening request's composition so only one round files it."""
        composition, self.composition = self.composition, None
        return composition

    # Round-boundary budget measurement; consumed once when the round records usage.
    budget: "RoundBudget | None" = field(default=None, repr=False)

    def take_budget(self) -> "RoundBudget | None":
        """The round's boundary measurement, once."""
        budget, self.budget = self.budget, None
        return budget

    # Monotonic completion time of the previous round, for inter-round gap reporting.
    last_round_at: float | None = field(default=None, repr=False)

    def begin_round(self, sanitized_history: History) -> None:
        """Start one `agent.run()` round: install the sanitized history and
        record its length as this round's baseline for `commit_round`."""
        self.history = sanitized_history
        self.round_baseline = len(sanitized_history)
        self.round_tail_parts = (
            len(getattr(sanitized_history[-1], "parts", None) or ())
            if sanitized_history
            else 0
        )

    def commit_round(self) -> None:
        """Fold this round's own new messages (since `begin_round`) into the
        turn's accumulator.

        Call before any reassignment of `history`/`run_history` (e.g.
        `carry_forward`) — the slice bounds come from `round_baseline`, set
        fresh by `begin_round` every iteration. Skipping this, or replacing
        it with a single slice taken once at the end of the turn against a
        fixed baseline, silently drops every tool call approved in an
        earlier round of a multi-round turn — exactly the turn a human had
        to approve a `Write` in.
        """
        if self.round_baseline > 0 and len(self.run_history) >= self.round_baseline:
            tail = self.run_history[self.round_baseline - 1]
            parts = getattr(tail, "parts", None)
            if (
                isinstance(parts, (list, tuple))
                and len(parts) > self.round_tail_parts
                and is_dataclass(tail)
            ):
                extra = list(parts[self.round_tail_parts :])
                prev = self.accumulated[-1] if self.accumulated else None
                prev_parts = getattr(prev, "parts", None)
                if (
                    prev is not None
                    and type(prev) is type(tail)
                    and is_dataclass(prev)
                    and isinstance(prev_parts, (list, tuple))
                    and len(prev_parts) == self.round_tail_parts
                ):
                    self.accumulated[-1] = replace(prev, parts=[*prev_parts, *extra])
                else:
                    self.accumulated.append(replace(tail, parts=extra))
        self.accumulated.extend(self.run_history[self.round_baseline :])

    def carry_forward(self) -> None:
        """After a resolved deferred-tool round, or a committed round that is
        regenerated from where it stopped: `history` becomes `run_history`
        unconditionally, so the summarizer is never reapplied mid-turn.
        `process_deferred_requests` already populated every resolved call's
        approval, so there is nothing left for a processor to do — reapplying
        one risks dropping the turn holding the approved call.
        """
        self.history = self.run_history

    @property
    def prune_floor(self) -> TurnPruneFloor:
        """The `drop_oldest_turn` floor implied by the current cursor state
        — see `TurnPruneFloor`."""
        return (
            TurnPruneFloor.KEEP_DEFERRED_TURN
            if self.results is not None
            else TurnPruneFloor.ANY_TURN_MAY_DROP
        )
