"""`/todo` draws the session's checklist from the store the plan tools write."""

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.plan.todo import (
    TodoInput,
    _render_todo_progress,
    todo_manager,
)
from zrb.llm.orchestration.custom_command.todo.command import create_todo_commands


@pytest.fixture
def store(tmp_path):
    """A todo store under *tmp_path*, so the home one is neither read nor written."""
    saved_dir, saved_todos = todo_manager.todo_dir, todo_manager.todos
    todo_manager.todo_dir, todo_manager.todos = tmp_path / "todos", {}
    yield todo_manager
    todo_manager.todo_dir, todo_manager.todos = saved_dir, saved_todos


class _FakeUI:
    """The parts of a UI `/todo` touches: the session name and the panel."""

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
    (command,) = create_todo_commands()
    assert command.handle({}, ui) == ""
    return ui.body


def _todos() -> "list[TodoInput]":
    return [
        {"content": "Write the parser", "status": "completed"},
        {"content": "Run the tests", "status": "in_progress"},
        {"content": "Push the branch", "status": "pending"},
    ]


def test_a_session_with_no_checklist_says_so(store):
    ui = _FakeUI()

    body = _show(ui)

    assert "No checklist for this session" in body
    assert ui.title == "Todo"


def test_the_panel_shows_the_counts_and_every_item(store):
    store.write_todos("chat", _todos())

    body = _show(_FakeUI())

    assert "session   chat" in body
    assert "1/3, 33%" in body
    assert "✅ 1 completed" in body
    assert "🔄 1 in progress" in body
    assert "☐ 1 pending" in body
    assert "Write the parser" in body
    assert "Push the branch" in body


def test_the_panel_carries_no_data_line(store):
    """`~DATA~` is the web frontend's parse target, not something to read."""
    store.write_todos("chat", _todos())

    assert "~DATA~" not in _show(_FakeUI())


def test_the_transcript_block_still_carries_the_data_line(store):
    """The panel dropped it; the block that feeds the web page must not lose it."""
    written = store.write_todos("chat", _todos())

    assert '"total":3' in _render_todo_progress(written)


def test_an_empty_list_is_a_list_not_a_missing_one(store):
    """`TodoWrite` with an empty list clears the plan; it does not un-write it."""
    store.write_todos("chat", [])

    body = _show(_FakeUI())

    assert "No checklist for this session" not in body
    assert "0/0" in body
    assert "the checklist is empty" in body


def test_a_ui_without_a_session_name_reads_the_ambient_one(store, monkeypatch):
    """The tools key the store on the ambient session when their argument is
    empty, so `/todo` must look under that same key — otherwise a checklist the
    model just wrote reads as no checklist at all."""
    store.write_todos("ambient", _todos())
    monkeypatch.setattr(
        "zrb.llm.orchestration.custom_command.todo.command.get_current_tool_session",
        lambda: "ambient",
    )

    body = _show(_FakeUI(session=""))

    assert "session   ambient" in body
    assert "Run the tests" in body

    body = _show(_FakeUI())

    assert "No checklist for this session" in body


def test_the_command_follows_the_configured_alias(store, monkeypatch):
    monkeypatch.setattr(
        CFG, "LLM_UI_COMMAND_TODO", ["/todo", "/plan-list"], raising=False
    )

    assert [command.command for command in create_todo_commands()] == [
        "/todo",
        "/plan-list",
    ]
