"""`/goal` reads the store the finish gate reads, and draws it in a panel.

The command answers a question about *this* session, so each test drives the
real command object and reads what the UI was asked to show.
"""

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.goal import goal_manager
from zrb.llm.orchestration.custom_command.goal.command import create_goal_commands


@pytest.fixture
def store(tmp_path):
    """A goal store under *tmp_path*, so the home one is neither read nor written."""
    saved_dir, saved_goals = goal_manager.goal_dir, goal_manager.goals
    goal_manager.goal_dir, goal_manager.goals = tmp_path / "goals", {}
    yield goal_manager
    goal_manager.goal_dir, goal_manager.goals = saved_dir, saved_goals


class _FakeUI:
    """The parts of a UI `/goal` touches: the session name and the panel."""

    session = property(lambda self: self)

    def __init__(self, session: str = "chat") -> None:
        self.conversation_session_name = session
        self.panels: list[tuple[str, str]] = []

    def show_panel(self, title: str, body: str) -> None:
        self.panels.append((title, body))

    @property
    def title(self) -> str:
        (title, _), *rest = self.panels
        return title

    @property
    def body(self) -> str:
        (_, body), *rest = self.panels
        return body


def _show(ui: _FakeUI) -> str:
    """Run the command the way the UI does: the reply lands in the panel."""
    (command,) = create_goal_commands()
    assert command.handle({}, ui) == ""
    return ui.body


def test_a_session_with_no_goal_says_so(store):
    ui = _FakeUI()

    body = _show(ui)

    assert "No goal for session 'chat'" in body
    assert ui.title == "Goal"


def test_the_panel_shows_the_contract_and_the_round(store):
    store.create_goal("chat", "Ship the parser fix", "its focused test passes", 3)

    body = _show(_FakeUI())

    assert "session   chat" in body
    assert "open · round 1 of 3" in body
    assert "Ship the parser fix" in body
    assert "its focused test passes" in body


def test_a_charged_round_moves_the_round_number(store):
    """The panel and the live-context line must agree on which round this is."""
    store.create_goal("chat", "Ship it", "the test passes", 3)
    store.increment_rounds("chat", "turn-1")

    assert "open · round 2 of 3" in _show(_FakeUI())


def test_a_blocked_goal_names_the_reason(store):
    store.create_goal("chat", "Ship it", "the test passes")
    store.update_goal("chat", "blocked", "the Nexus token expired")

    body = _show(_FakeUI())

    assert "status    blocked" in body
    assert "the Nexus token expired" in body


def test_a_finished_goal_reads_complete(store):
    store.create_goal("chat", "Ship it", "the test passes")
    store.update_goal("chat", "complete")

    body = _show(_FakeUI())

    assert "status    complete" in body
    assert "round" not in body


def test_a_multi_line_objective_is_folded_onto_one_line(store):
    """An objective is model-authored: a line break must not become a second row."""
    store.create_goal("chat", "Ship it\nin two steps", "the test passes")

    body = _show(_FakeUI())

    assert "    Ship it in two steps" in body


def test_the_command_follows_the_configured_alias(store, monkeypatch):
    monkeypatch.setattr(
        CFG, "LLM_UI_COMMAND_GOAL", ["/goal", "/objective"], raising=False
    )

    assert [command.command for command in create_goal_commands()] == [
        "/goal",
        "/objective",
    ]
