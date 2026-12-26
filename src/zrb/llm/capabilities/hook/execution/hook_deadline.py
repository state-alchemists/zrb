"""How long the hook that is running now may still run: the budget it can read.

The manager bounds a fire-and-forget hook with `wait_for(timeout)`. A hook that
cannot see that bound finds out only when the cancel lands, and a cancelled
agent hook has lost everything it had not yet written. So the manager binds the
bound here for the length of the call, and an agent hook reads it
(`hook_budget.HookBudget`) to wrap up while it can still answer.

Nothing here imports a model library: the manager reaches it on every event.
"""

from __future__ import annotations

import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from zrb.util.contextvar_scope import scoped


@dataclass(frozen=True)
class HookDeadline:
    """When a hook's budget began and how many seconds it holds."""

    started_at: float
    timeout: float

    def fraction_spent(self, now: float | None = None) -> float:
        """The share of the budget used, `0.0` at the start and `1.0` at the cancel."""
        elapsed = (time.monotonic() if now is None else now) - self.started_at
        return max(elapsed, 0.0) / self.timeout


_current_hook_deadline: ContextVar[HookDeadline | None] = ContextVar(
    "current_hook_deadline", default=None
)


def get_hook_deadline() -> HookDeadline | None:
    """The budget the running hook is bound to, or `None` when nothing bounds it."""
    return _current_hook_deadline.get()


@contextmanager
def hook_deadline(timeout: float) -> Generator[None]:
    """Bind a budget of *timeout* seconds, counted from now, for the `with` block."""
    with scoped(_current_hook_deadline, HookDeadline(time.monotonic(), timeout)):
        yield


@contextmanager
def hook_deadline_share(parts: int) -> Generator[None]:
    """Bind one *parts*-th of what is left of the bound budget, for the block.

    A hook that does several things in one call (the review batch reviews two
    batches when the day changes as one fills) must not let the first spend the
    budget the second reads, or the second begins already wrapping up. The real
    cancel is unchanged: this only moves the clock the hook reads. A hook with no
    bound budget has nothing to share, and one whose budget is already spent keeps
    reading it as spent.
    """
    current = get_hook_deadline()
    if current is None or parts <= 1:
        yield
        return
    remaining = current.timeout * (1.0 - current.fraction_spent())
    if remaining <= 0:
        yield
        return
    with hook_deadline(remaining / parts):
        yield
