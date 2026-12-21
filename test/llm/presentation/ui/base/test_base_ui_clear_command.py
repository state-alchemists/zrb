"""`/clear`: a new session without leaving the chat.

The session being left stays on disk under its own name, so the command only
moves the UI onto a fresh name and empties what the screen shows. Driven through
`is_clear_handled`, the way `test_base_ui_conversation_commands.py` drives
`/load`.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.presentation.ui.base.ui import BaseUI


class _ClearUI(BaseUI):
    def append_to_output(self, *values, sep=" ", end="\n", kind="text", **kwargs):
        self.outputs.append(sep.join(str(v) for v in values))

    async def ask_user(self, prompt: str) -> str:
        return "yes"

    async def run_interactive_command(self, cmd, shell=False):
        return 0

    async def run_async(self) -> str:
        return self.last_output

    def reset_transcript(self) -> None:
        self.resets += 1


@pytest.fixture
def clear_ui():
    ui = _ClearUI(
        ctx=Context(SharedContext(), "test", 0, ""),
        llm_task=MagicMock(),
        history_manager=MagicMock(),
        ui_config=UIConfig(
            conversation_session_name="old-session",
            clear_commands=["/clear", "/new"],
            load_commands=["/load"],
        ),
    )
    ui.outputs = []
    ui.resets = 0
    ui.execute_hook_blocking = AsyncMock(return_value=[])
    ui.execute_hook = MagicMock()
    ui.history_manager.load.return_value = ["a saved turn"]
    return ui


async def _clear(ui, text="/clear"):
    await ui.dispatch_command(text)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["/clear", "/new", " /CLEAR "])
async def test_clear_moves_to_a_new_session(clear_ui, text):
    await _clear(clear_ui, text)
    assert clear_ui.conversation_session_name not in ("", "old-session")


@pytest.mark.asyncio
async def test_each_clear_gets_its_own_session(clear_ui):
    await _clear(clear_ui)
    first = clear_ui.conversation_session_name
    await _clear(clear_ui)
    assert clear_ui.conversation_session_name != first


@pytest.mark.asyncio
async def test_clear_empties_the_screen_and_the_usage_totals(clear_ui):
    await _clear(clear_ui)
    assert clear_ui.resets == 1
    assert clear_ui.usage.session_token_usage == (0, 0)


@pytest.mark.asyncio
async def test_clear_drops_attachments_staged_for_the_old_session(clear_ui):
    clear_ui.pending_attachments.append("leftover")
    await _clear(clear_ui)
    assert clear_ui.pending_attachments == []


@pytest.mark.asyncio
async def test_clear_names_the_way_back_to_the_previous_session(clear_ui):
    await _clear(clear_ui)
    notice = "".join(clear_ui.outputs)
    assert "New session" in notice
    assert "/load old-session" in notice


@pytest.mark.asyncio
async def test_clear_offers_no_way_back_to_a_session_with_nothing_saved(clear_ui):
    clear_ui.history_manager.load.return_value = []
    await _clear(clear_ui)
    assert "/load" not in "".join(clear_ui.outputs)


@pytest.mark.asyncio
async def test_clear_survives_a_history_manager_that_cannot_read(clear_ui):
    clear_ui.history_manager.load.side_effect = OSError("boom")
    await _clear(clear_ui)
    assert clear_ui.conversation_session_name != "old-session"
    assert "/load" not in "".join(clear_ui.outputs)


@pytest.mark.parametrize("text", ["/clear now", "clear", "/clea"])
def test_anything_else_is_a_message_not_a_clear(clear_ui, text):
    assert clear_ui.classify_input(text) == "message"


@pytest.mark.parametrize("text", ["/clear", "/new"])
def test_clear_is_a_command_that_waits_out_a_running_turn(clear_ui, text):
    """Classified like `/load`: refused mid-turn rather than run under it."""
    assert clear_ui.classify_input(text) == "command"


@pytest.mark.asyncio
async def test_clear_drops_messages_still_waiting_to_start(clear_ui, monkeypatch):
    """They were typed for the session being left, not the one `/clear` starts."""
    # Two submits this close are one pasted message otherwise.
    monkeypatch.setenv("ZRB_LLM_UI_PASTE_MERGE_WINDOW", "0")
    clear_ui.submit_user_message(clear_ui.llm_task, "finish this")
    clear_ui.submit_user_message(clear_ui.llm_task, "and this")
    assert len(clear_ui.effective_message_queue.pending()) == 2

    await _clear(clear_ui)

    assert clear_ui.effective_message_queue.pending() == ()
    assert "2 queued message(s) dropped" in "".join(clear_ui.outputs)


@pytest.mark.asyncio
async def test_clear_says_nothing_about_a_queue_that_was_empty(clear_ui):
    await _clear(clear_ui)
    assert "dropped" not in "".join(clear_ui.outputs)


@pytest.mark.asyncio
async def test_clear_does_not_take_a_name_a_saved_conversation_holds(
    clear_ui, monkeypatch
):
    from zrb.llm.presentation.ui.base import conversation_commands

    draws = iter(["taken-1111", "taken-2222", "free-3333"])
    monkeypatch.setattr(conversation_commands, "get_random_name", lambda: next(draws))
    clear_ui.history_manager.load.side_effect = lambda name: (
        ["saved"] if name.startswith("taken") or name == "old-session" else []
    )

    await _clear(clear_ui)

    assert clear_ui.conversation_session_name == "free-3333"


@pytest.mark.asyncio
async def test_clear_settles_for_the_last_draw_when_every_name_is_taken(
    clear_ui, monkeypatch
):
    from zrb.llm.presentation.ui.base import conversation_commands

    monkeypatch.setattr(conversation_commands, "get_random_name", lambda: "taken-0000")
    clear_ui.history_manager.load.return_value = ["saved"]

    await _clear(clear_ui)

    assert clear_ui.conversation_session_name == "taken-0000"
