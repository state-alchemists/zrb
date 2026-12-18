"""State threaded through the agent run loop.

``commit_round`` and ``carry_forward`` centralize the transitions that protect
multi-round history; other fields are mutated directly by the loop."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, is_dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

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
    # The model's output: whatever the agent's `output_type` produced, which is
    # chosen at runtime, so a static type here would be a guess.
    output: Any = None
    # The answer for a reader that is not the screen: a structured reply as the
    # `final_result` call it was sent as, a text turn as its text. Empty until a
    # round produces an answer, and the payload falls back to `output`.
    answer: str = ""
    # A voice turn's own fields: what the ear hears and the tone it names.
    # `None` when the turn answered in plain text, which is how the Stop hook
    # tells the two shapes apart.
    spoken: str | None = None
    emotion: str = ""
    # Whether `spoken` was cut from the text answer rather than named by the
    # reply's own field. A prose answer is spoken as it streams, so the hook must
    # not say its opening again; a reply that answered in a call wrote no text,
    # so its line is still owed.
    spoken_from_body: bool = False
    run_history: History = field(default_factory=list)
    # This whole logical turn's new messages, accumulated per `commit_round`
    # call — NOT a single slice taken at the end against a fixed baseline.
    # See `commit_round`'s docstring for why that distinction matters.
    accumulated: History = field(default_factory=list)
    round_baseline: int = field(default=0, repr=False)
    # Parts already on `history[-1]` when `begin_round` snapshots the baseline.
    # If `ensure_alternating_roles` merges this round's opening prompt into that
    # trailing request (e.g. a Stop-hook continuation after a `final_result`
    # acknowledgement), `commit_round` extracts the newly appended parts so
    # `accumulated` still carries the round's prompt.
    round_tail_parts: int = field(default=0, repr=False)
    # Names this turn — one `_execution_loop`, every round a Stop hook adds
    # included — for a hook keeping per-turn state (the Stop payload's
    # `turn_id`). Unique, unlike the run scope, which is the conversation's
    # name and may be shared by concurrent sessions.
    turn_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    # When this turn opened — the cursor is built once, before the first round, so
    # this is the turn's start and not a round's. The Stop payload carries it as
    # `turn_started_at`, and a diary paragraph needs it: the hook fires at the
    # turn's end, and an end-only clock dates a request made at nine to ten.
    started_at: datetime = field(default_factory=lambda: datetime.now().astimezone())
    # The last model request this turn sent and the response it got, for a side
    # agent to fork so it reads the turn from the provider's cache (ADR-0155).
    # Rounds overwrite it; a round that failed keeps the last one answered.
    last_request: "RequestSnapshot | None" = field(default=None, repr=False)
    # How many request rows this turn has written, so the next round numbers its
    # own from where the last one stopped — a retried round included
    # (`request_log.record_round_requests`).
    requests: int = field(default=0, repr=False)
    # Where the turn's opening request's input went, until the first round
    # writes it down. Only that round carries it: the request it describes is
    # the one prepared before the loop started.
    composition: "ContextComposition | None" = field(default=None, repr=False)

    def take_composition(self) -> "ContextComposition | None":
        """The composition, once — the round that sends the prepared request takes it.

        Cleared on read so a later round cannot file it under a request it does
        not describe: by then the history has grown by this round's own answer.
        """
        composition, self.composition = self.composition, None
        return composition

    # What the trigger would have seen at this round's boundary (`round_budget`),
    # measured before every round and taken by the round that writes a line.
    # Cleared on read for the same reason as the composition: a round that failed
    # before recording must not have its measurement filed under its retry, which
    # measures the history again.
    budget: "RoundBudget | None" = field(default=None, repr=False)

    def take_budget(self) -> "RoundBudget | None":
        """The round's boundary measurement, once."""
        budget, self.budget = self.budget, None
        return budget

    # When the previous round finished, monotonic. The wait before this one is
    # what the provider's prompt cache turns on: a rewrite right after a round is
    # cheap, and one after a pause pays the whole history again.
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
