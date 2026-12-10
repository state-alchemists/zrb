"""`/todo`: the session's checklist, from the store the tools write.

`TodoWrite` broadcasts the list into the transcript as it changes, and a
transcript scrolls: by the time someone wants to know which item is still open,
the block carrying it is twenty screens up. This command reads the same store
and draws it in the panel above the input, so the checklist can be looked at
without making the model repeat itself.

The list itself is rendered by `render_todo_progress`'s own helpers, so the
panel and the mid-turn block can never say different things about the same list.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.plan.todo import (
    TodoDocument,
    todo_entry_lines,
    todo_manager,
    todo_summary,
)
from zrb.llm.contracts.shared.ambient_state import get_current_tool_session
from zrb.llm.orchestration.custom_command.action_command import ActionCommand
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.orchestration.custom_command.session_state import (
    format_stamp,
    get_ui_session_name,
)

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI


def create_todo_commands() -> list[AnyCustomCommand]:
    """One command per configured alias, `/todo` unless the deployment says otherwise."""
    return [
        ActionCommand(
            alias,
            _handle_todo,
            description=(
                "/todo — the checklist this session is working through, and "
                "which items are done"
            ),
            can_run_while_thinking=True,
            panel_title="Todo",
        )
        for alias in CFG.LLM_UI_COMMAND_TODO
    ]


def render_todo(todo_data: TodoDocument | None, session: str) -> str:
    """The checklist as a panel body: whose list it is, then the items.

    An absent document is a real answer — the session has no plan — and it says
    so instead of drawing an empty list. A document that exists with nothing on
    it is the other situation: `TodoWrite` was called with an empty list to
    clear the plan, so the panel reports an empty checklist rather than
    pretending the session never had one.
    """
    if todo_data is None:
        return (
            f"  session   {session}\n\n"
            "  No checklist for this session: the model opens one with\n"
            "  TodoWrite when a job has more than a couple of steps."
        )
    items = todo_entry_lines(todo_data) or ["  (the checklist is empty)"]
    lines = [
        f"  session   {session}",
        f"  updated   {format_stamp(todo_data.get('updated_at', ''))}",
        "",
        f"  {todo_summary(todo_data)}",
        "",
        *items,
    ]
    return "\n".join(lines)


def _handle_todo(kwargs: dict[str, str], ui: "AnyUI | None") -> str:
    # The todo tools key the store on the ambient session when their argument is
    # empty, so a UI that cannot name itself must read that same key: otherwise
    # `/todo` reports "no checklist" for a session that has one.
    session = get_ui_session_name(ui) or get_current_tool_session()
    return render_todo(todo_manager.get_todos(session), session)
