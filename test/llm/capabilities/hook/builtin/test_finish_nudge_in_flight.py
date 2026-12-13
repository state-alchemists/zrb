"""A turn that ends with work in flight is waiting, not unfinished.

The gate asks a judge "did this turn finish the job?". When a shell handle, a
delegated agent or a queued message is still live, the next turn already says
what happened — the command wakes the session when it exits, a finished
delegation is announced in the live context, and a queued message starts the
next turn by itself — so the judge would spend a model call to learn news the
turn is about to read. The gate answers for free instead.

An open goal is the opposite case: it is a contract this session wrote, and the
gate holds the turn to it before asking anything about what is in flight.
"""

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.shared.ambient_state import set_current_tool_session
from zrb.llm.contracts.shared.goal_store import goal_manager

_UNFINISHED = "unfinished — the tests named in the job were never run."


def _asked(text: str = "Fix the parser and run its tests.") -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=text)])


def _said(text: str = "The parser is fixed.") -> ModelResponse:
    return ModelResponse(parts=[TextPart(content=text)])


class _Registry:
    """A registry that answers the one question the gate asks it."""

    def __init__(self, live: bool) -> None:
        self._live = live

    def has_live_process(self, session_id=None) -> bool:
        return self._live

    def has_live_handle(self, owner="") -> bool:
        return self._live


def _registries(monkeypatch, *, live_process: bool, live_handle: bool) -> None:
    """Answer both registries without starting a process or a sub-agent."""
    monkeypatch.setattr(
        "zrb.llm.capabilities.tool.shell.background.registry.get_shell_background_registry",
        lambda: _Registry(live_process),
    )
    monkeypatch.setattr(
        "zrb.llm.capabilities.tool.delegate.background.get_background_registry",
        lambda: _Registry(live_handle),
    )


@pytest.fixture
def goal_store(tmp_path):
    saved_dir, saved_goals = goal_manager.goal_dir, goal_manager.goals
    goal_manager.goal_dir, goal_manager.goals = tmp_path / "goals", {}
    set_current_tool_session("goal-session")
    yield goal_manager
    set_current_tool_session("default")
    goal_manager.goal_dir, goal_manager.goals = saved_dir, saved_goals


@pytest.mark.asyncio
async def test_a_queued_message_makes_the_turn_waiting(
    gate, stop, blocked, monkeypatch
):
    """The user's words are the next turn: a verdict on this one is superseded
    before it is read."""
    _registries(monkeypatch, live_process=False, live_handle=False)
    with gate(report=_UNFINISHED) as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager, turn=[_asked(), _said()], turn_id="t1", queued_message=True
        )

    assert blocked(results) == []
    assert seen == [], "a queue is not a model call's question"


@pytest.mark.asyncio
async def test_a_live_background_command_makes_the_turn_waiting(
    gate, stop, blocked, monkeypatch
):
    _registries(monkeypatch, live_process=True, live_handle=False)
    with gate(report=_UNFINISHED) as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(manager, turn=[_asked(), _said()], turn_id="t1")

    assert blocked(results) == []
    assert seen == []


@pytest.mark.asyncio
async def test_a_live_delegation_makes_the_turn_waiting(
    gate, stop, blocked, monkeypatch
):
    _registries(monkeypatch, live_process=False, live_handle=True)
    with gate(report=_UNFINISHED) as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(manager, turn=[_asked(), _said()], turn_id="t1")

    assert blocked(results) == []
    assert seen == []


@pytest.mark.asyncio
async def test_an_open_goal_still_holds_the_turn_with_nothing_in_flight(
    gate, stop, blocked, monkeypatch, goal_store
):
    _registries(monkeypatch, live_process=False, live_handle=False)
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal("goal-session", "Ship the parser fix", "its tests pass")
        results = await stop(manager, turn=[_asked(), _said()], turn_id="t1")

    assert seen == [], "the gate did not pay for a verdict"
    reasons = [result.reason for result in blocked(results)]
    assert len(reasons) == 1
    assert "Ship the parser fix" in reasons[0]
    assert goal_store.get_goal("goal-session")["rounds_used"] == 1
