"""Ambient state for an agent run — UI, tool confirmation, YOLO, approval channel.

Set by `run_agent` (`agent/run/runner.py`) at the start of a turn; read by
sub-agents, delegate tools and UI callbacks that don't receive them as
arguments.

Lives outside `zrb.llm.engine.agent` so leaf modules (`tool/ask.py`, `tool/shell.py`,
`ui/base/ui.py`, ...) can read it without loading that package's `__init__`,
which would be circular (see `test/architecture/test_circular_import_allowlist.py`).
Outside `zrb.llm.engine.agent.run`, use the typed getters rather than the raw vars.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, TypeAlias

from zrb.util.contextvar_scope import scoped

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.capabilities.tool_call.handler import ToolCallHandler
    from zrb.llm.contracts.config.limiter import LLMLimiter
    from zrb.llm.contracts.types import ToolApproved, ToolCallPart, ToolDenied
    from zrb.llm.presentation.ui.any_ui import AnyUI

    AnyToolConfirmation: TypeAlias = (
        Callable[
            [ToolCallPart],
            ToolApproved | ToolDenied | Awaitable[ToolApproved | ToolDenied],
        ]
        | ToolCallHandler
        | None
    )
else:
    AnyToolConfirmation: TypeAlias = Any


@dataclass(frozen=True, eq=False)
class RunScope:
    """Everything one agent run carries, as one immutable value.

    `run_agent` binds it as `current_run_scope` for the life of the run. It is
    the typed carrier for what is otherwise a dozen separate `ContextVar`s
    (ADR-0004); those stay bound beside it until their readers have moved
    (docs/technical-specs/context-propagation.md). Policies (permission,
    sandbox, agent mode) are not here: they change mid-run, so they stay
    ambient.

    `eq=False`: a scope is an identity, and comparing two would walk their
    whole parent chains and every collaborator they hold.
    """

    ui: "AnyUI | None"
    tool_confirmation: AnyToolConfirmation
    yolo: bool
    approval_channel: "AnyApprovalChannel | None"
    hook_manager: "HookManager | None"
    limiter: "LLMLimiter | None"
    model: "str | Model | None"
    small_model: "str | Model | None"
    multimodal_model: "str | Model | None"
    # Identifies the run to tools that keep per-conversation state
    # (file_observation.py): the session name for a top-level run, a fresh id
    # for a delegated sub-agent, which has not seen what its parent observed.
    run_id: str
    # The run this one was started from inside (a sub-agent, a hook agent, a
    # skill), or None for the user's own turn. Chains upward, so a scope can
    # name every run above it.
    parent: "RunScope | None"
    # The id of the turn this run works on, shared by its request rows, its
    # Stop payload and its trace lines.
    turn_id: str

    @property
    def is_nested(self) -> bool:
        """Whether this run was started from inside another one."""
        return self.parent is not None


# Stands in as the parent of a nested run whose enclosing run is not bound: a
# live sub-agent's continuation resumes after the delegating run has ended, and a
# caller may mark a run nested knowing only that it is a sub-agent's turn. Such
# a run still has a parent, so `nested` stays `parent is not None`.
UNBOUND_PARENT_RUN = RunScope(
    ui=None,
    tool_confirmation=None,
    yolo=False,
    approval_channel=None,
    hook_manager=None,
    limiter=None,
    model=None,
    small_model=None,
    multimodal_model=None,
    run_id="",
    parent=None,
    turn_id="",
)


def without_caller_authority(scope: RunScope) -> RunScope:
    """*scope* with the UI, tool confirmation and approval channel cleared on
    it and on every scope above it.

    A hook must not reach the caller's UI or approval authority, and clearing
    only the top scope would leave them one `.parent` away. The chain itself is
    kept, so `is_nested` still answers as it did for the caller."""
    parent = None if scope.parent is None else without_caller_authority(scope.parent)
    return replace(
        scope, ui=None, tool_confirmation=None, approval_channel=None, parent=parent
    )


current_run_scope: ContextVar["RunScope | None"] = ContextVar(
    "current_run_scope", default=None
)

current_ui: ContextVar["AnyUI | None"] = ContextVar("current_ui", default=None)

# Told which hook holds the turn, by name, as it starts and finishes. A ContextVar
# rather than state on the manager: a manager can be shared by concurrent runs,
# and a per-run observer stored on it would report one session's hooks to
# another session's status line. A UI binds this for its turn and nothing else
# sees it.
current_hook_state_observer: ContextVar["Callable[[str, bool], None] | None"] = (
    ContextVar("current_hook_state_observer", default=None)
)

# Draws a turn's finished answer the moment its text exists, which is before
# the Stop hooks run: a judge reading the turn for half a minute must not hold
# the answer off the screen. Bound by the UI running the turn, so an engine run
# with no surface to draw on leaves it unset and nothing happens.
current_answer_presenter: ContextVar["Callable[[str], None] | None"] = ContextVar(
    "current_answer_presenter", default=None
)

# Propagates the approval channel to nested agents. Defined here, not in
# `approval/`, so this layer-0 module imports nothing from a higher one.
current_approval_channel: ContextVar["AnyApprovalChannel | None"] = ContextVar(
    "current_approval_channel", default=None
)
current_tool_confirmation: ContextVar[AnyToolConfirmation] = ContextVar(
    "current_tool_confirmation", default=None
)
current_yolo: ContextVar[bool] = ContextVar("current_yolo", default=False)
# The hook manager active for the current run. Read by nested tools (e.g. the
# delegate tool fires SubagentStart/Stop on the parent run's manager).
current_hook_manager: ContextVar["HookManager | None"] = ContextVar(
    "current_hook_manager", default=None
)
# Identifies "this agent run" to tools that keep per-conversation state
# (file_observation.py). Stable across turns of a top-level conversation (its
# session name); a delegated sub-agent gets a fresh uuid4, since it has not
# seen what its parent observed.
current_agent_run_scope: ContextVar[str] = ContextVar(
    "current_agent_run_scope", default=""
)
# Whether this run was started from inside another one: a hook that runs an
# agent of its own (the memory reviewer), a sub-agent, a skill. Its hooks see
# the turn's events too, and nothing in a prompt or a tool-call payload says
# which run it belongs to, so a listener that paints a state from those events
# cannot tell a background run from the user's own turn without this.
current_nested_run: ContextVar[bool] = ContextVar("current_nested_run", default=False)
# The id of the turn this run is working on, shared by the turn's request rows,
# its Stop payload and its trace lines. Empty outside a run.
current_turn_id: ContextVar[str] = ContextVar("current_turn_id", default="")
# A turn id minted before its run exists: a task builds its agent (and resolves
# the model) first, and those trace lines must carry the id the run then uses.
# The run takes it, binds it as `current_turn_id` and clears this, so a nested
# run started inside the turn mints its own.
pending_turn_id: ContextVar[str] = ContextVar("pending_turn_id", default="")
# The session's `/model small ...` / `/model multimodal ...` override, or None;
# helpers fall back to `resolve_configured_small_model()`/`..._multimodal_model()`.
current_small_model: ContextVar["str | Model | None"] = ContextVar(
    "current_small_model", default=None
)
current_multimodal_model: ContextVar["str | Model | None"] = ContextVar(
    "current_multimodal_model", default=None
)
# The main model this run uses (reflecting `/model` or `--model`).
# `resolve_configured_small_model` falls back to it before `CFG.LLM_MODEL`,
# whose provider may lack credentials.
current_model: ContextVar["str | Model | None"] = ContextVar(
    "current_model", default=None
)
# The current run's limiter, for tools that make model calls of their own.
current_llm_limiter: ContextVar["LLMLimiter | None"] = ContextVar(
    "current_llm_limiter", default=None
)


def get_current_run_scope() -> "RunScope | None":
    """Return the scope of the current agent run, or None outside one."""
    return current_run_scope.get()


@contextmanager
def override_run_scope(**changes: object) -> Iterator[None]:
    """Bind a copy of the current scope with *changes*, for the `with` block.

    The one way to narrow a run's scope in place — a hook that must not reach
    the UI, a sub-agent resuming under captured authority — so the scope stays
    in step with the `ContextVar` the caller rebinds beside it. Does nothing
    outside a run: the old variable alone is then what readers see.
    """
    scope = current_run_scope.get()
    if scope is None:
        yield
        return
    with scoped(current_run_scope, replace(scope, **changes)):
        yield


def get_current_ui() -> "AnyUI | None":
    """Return the UI active for the current agent run, or None if unset."""
    scope = current_run_scope.get()
    return current_ui.get() if scope is None else scope.ui


def get_current_tool_confirmation() -> AnyToolConfirmation:
    """Return the tool-confirmation callback active for the current agent run."""
    scope = current_run_scope.get()
    return current_tool_confirmation.get() if scope is None else scope.tool_confirmation


def get_current_yolo() -> bool:
    """Return the YOLO (auto-approve) flag for the current agent run."""
    scope = current_run_scope.get()
    return current_yolo.get() if scope is None else scope.yolo


def get_current_approval_channel() -> "AnyApprovalChannel | None":
    """Return the approval channel active for the current agent run, or None."""
    scope = current_run_scope.get()
    return current_approval_channel.get() if scope is None else scope.approval_channel


def get_current_llm_limiter() -> "LLMLimiter | None":
    """Return the limiter active for the current agent run, or None."""
    scope = current_run_scope.get()
    return current_llm_limiter.get() if scope is None else scope.limiter


def get_current_hook_manager() -> "HookManager | None":
    """Return the hook manager active for the current agent run, or None."""
    scope = current_run_scope.get()
    return current_hook_manager.get() if scope is None else scope.hook_manager


def get_current_agent_run_scope() -> str:
    """Return the id identifying the current agent run."""
    scope = current_run_scope.get()
    return current_agent_run_scope.get() if scope is None else scope.run_id


def is_current_run_nested() -> bool:
    """Whether the current agent run was started from inside another one."""
    scope = current_run_scope.get()
    return current_nested_run.get() if scope is None else scope.is_nested


def get_current_turn_id() -> str:
    """Return the id of the turn the current run works on, or "" outside a run."""
    scope = current_run_scope.get()
    return current_turn_id.get() if scope is None else scope.turn_id


def get_current_small_model() -> "str | Model | None":
    """Return the current run's small-model override, or None if unset."""
    scope = current_run_scope.get()
    return current_small_model.get() if scope is None else scope.small_model


def get_current_model() -> "str | Model | None":
    """Return the main model of the current agent run, or None outside a run."""
    scope = current_run_scope.get()
    return current_model.get() if scope is None else scope.model


def get_current_multimodal_model() -> "str | Model | None":
    """Return the current run's multimodal-model override, or None if unset."""
    scope = current_run_scope.get()
    return current_multimodal_model.get() if scope is None else scope.multimodal_model


__all__ = [
    "without_caller_authority",
    "RunScope",
    "UNBOUND_PARENT_RUN",
    "current_run_scope",
    "get_current_run_scope",
    "override_run_scope",
    "current_ui",
    "current_hook_state_observer",
    "current_answer_presenter",
    "current_tool_confirmation",
    "current_yolo",
    "current_approval_channel",
    "current_hook_manager",
    "current_llm_limiter",
    "current_agent_run_scope",
    "current_nested_run",
    "current_turn_id",
    "pending_turn_id",
    "is_current_run_nested",
    "current_small_model",
    "current_multimodal_model",
    "current_model",
    "get_current_ui",
    "get_current_tool_confirmation",
    "get_current_yolo",
    "get_current_approval_channel",
    "get_current_hook_manager",
    "get_current_llm_limiter",
    "get_current_agent_run_scope",
    "get_current_turn_id",
    "get_current_small_model",
    "get_current_model",
    "get_current_multimodal_model",
]
