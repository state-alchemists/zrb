"""Ctrl+E hands the draft to the user's editor and puts it back in the prompt."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import fields
from typing import cast
from unittest.mock import AsyncMock, MagicMock

from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.capabilities.tool_call import edit_util
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.contracts.ui.any_agent_output import AnyAgentOutput
from zrb.llm.presentation.ui.default.app.layout import create_input_field


def _config(**overrides) -> UIConfig:
    """A `UIConfig` with every slash-command list empty, as `test_layout` builds it."""
    empty = {f.name: [] for f in fields(UIConfig) if f.name.endswith("_commands")}
    return UIConfig(**{**empty, **overrides})


class _FakeInput:
    """Stands in for `ui.input`; writes *replacement* where the editor would."""

    def __init__(self, replacement: str | None):
        self.replacement = replacement
        self.calls: list[list[str]] = []

    async def run_interactive_command(self, cmd, shell=False):
        self.calls.append(list(cmd))
        if self.replacement is not None:
            with open(cmd[1], "w", encoding="utf-8") as file:
                file.write(self.replacement)


def _ui(replacement: str | None) -> tuple[AnyAgentOutput, _FakeInput]:
    """A UI whose only job is to answer `run_interactive_command`."""
    fake_input = _FakeInput(replacement)
    ui = MagicMock(spec=AnyAgentOutput)
    ui.input = fake_input
    return cast(AnyAgentOutput, ui), fake_input


def _press_ctrl_e(field, event) -> None:
    """Fire Ctrl+E at *field* the way prompt_toolkit would."""
    key_bindings = field.control.key_bindings
    assert key_bindings is not None
    bindings = key_bindings.get_bindings_for_keys(("c-e",))
    assert bindings, "Ctrl+E is not bound on the input field"
    handler = cast(Callable[[object], Awaitable[None]], bindings[0].handler)
    asyncio.run(handler(event))


class TestEditTextViaEditor:
    def test_returns_what_the_editor_saved(self):
        ui, _ = _ui("a longer draft")

        assert asyncio.run(edit_util.edit_text_via_editor(ui, "draft")) == (
            "a longer draft"
        )

    def test_returns_none_when_the_draft_came_back_unchanged(self):
        ui, _ = _ui("draft")

        assert asyncio.run(edit_util.edit_text_via_editor(ui, "draft")) is None

    def test_returns_none_when_the_editor_saved_nothing(self):
        ui, _ = _ui(None)

        assert asyncio.run(edit_util.edit_text_via_editor(ui, "draft")) is None

    def test_opens_a_markdown_file_and_removes_it_afterwards(self):
        ui, fake_input = _ui("x")

        asyncio.run(edit_util.edit_text_via_editor(ui, "draft"))

        _, path = fake_input.calls[0]
        assert path.endswith(".md")
        assert not os.path.exists(path)


class TestCtrlEBinding:
    def test_ctrl_e_awaits_the_editor_handler(self):
        handler = AsyncMock()
        field = create_input_field(
            history_manager=MagicMock(spec=AnyHistoryManager),
            ui_config=_config(),
            edit_in_editor=handler,
        )

        event = MagicMock()
        _press_ctrl_e(field, event)

        handler.assert_awaited_once_with(event)

    def test_ctrl_e_does_nothing_without_a_handler(self):
        field = create_input_field(
            history_manager=MagicMock(spec=AnyHistoryManager),
            ui_config=_config(),
        )

        _press_ctrl_e(field, MagicMock())
