"""A compaction archives under the conversation the user is in now."""

from unittest.mock import MagicMock

from zrb.llm.contracts.shared.agent_state import current_ui
from zrb.llm.orchestration.task.chat.execution import _get_compaction_session_name


def _ui(name: str) -> MagicMock:
    ui = MagicMock()
    ui.session.conversation_session_name = name
    return ui


def test_a_renamed_conversation_is_archived_under_its_new_name():
    token = current_ui.set(_ui("renamed-by-save"))
    try:
        assert _get_compaction_session_name("started-as") == "renamed-by-save"
    finally:
        current_ui.reset(token)


def test_a_ui_without_a_name_yet_falls_back_to_the_starting_name():
    token = current_ui.set(_ui(""))
    try:
        assert _get_compaction_session_name("started-as") == "started-as"
    finally:
        current_ui.reset(token)


def test_a_headless_run_keeps_one_name_across_compactions():
    # Resolving a blank name afresh would mint a new random one every time.
    assert _get_compaction_session_name("started-as") == "started-as"
    assert _get_compaction_session_name("started-as") == "started-as"
