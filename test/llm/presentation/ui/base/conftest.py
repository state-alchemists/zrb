"""Shared `BaseUI` stand-in for the `llm/presentation/ui/base` command tests."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest

from zrb.config.config import CFG
from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.presentation.ui.base.commands import BaseUICommands
from zrb.llm.presentation.ui.base.persona_state import BaseUIPersonaState
from zrb.llm.presentation.ui.base.ui import BaseUI
from zrb.llm.presentation.ui.base.usage import BaseUIUsage

from .base_ui_support import ConcreteUI


class MockUI:
    """Stand-in for `BaseUI` that composes a real `BaseUICommands(self)` and
    forwards attribute lookups to it and its parts."""

    display = property(lambda self: self)

    def __init__(self):
        self.exit_commands = ["/exit"]
        self.info_commands = ["/help"]
        self.save_commands = ["/save"]
        self.load_commands = ["/load"]
        self.rewind_commands = ["/rewind"]
        self.redirect_output_commands = ["/redirect"]
        self.attach_commands = ["/attach"]
        self.yolo_toggle_commands = ["/yolo"]
        self.sandbox_commands = ["/sandbox"]
        self.judge_commands = ["/judge"]
        self.set_model_commands = ["/model"]
        self.set_commands = ["/set"]
        self.exec_commands = ["/exec"]
        self.btw_commands = ["/btw"]
        self.plan_commands = ["/plan"]
        self.summarize_commands = ["/summarize"]
        self.copy_commands = []
        self.clear_commands = []
        self.custom_commands = []

        self.execute_hook = MagicMock()
        self.execute_hook_blocking = AsyncMock(return_value=[])
        self.history_manager = MagicMock()
        self.replay_history = MagicMock()
        self.usage = BaseUIUsage()
        self.persona = BaseUIPersonaState()
        self.snapshot_manager = MagicMock()
        self.snapshot_manager.unavailable_reason = ""
        self.message_queue = asyncio.Queue()
        self.multi_ui_parent = None
        self.pending_attachments = []
        self.is_thinking = False
        self.running_llm_task = None
        self.background_tasks = set()
        self.llm_task = MagicMock()
        self.llm_task.get_system_prompt.return_value = "mock system prompt"
        self.llm_task.llm_config.model = "mock-model"
        self.llm_task.llm_config.resolve_model.return_value = "mock-resolved-model"
        self.ctx = MagicMock()
        self.model = "test-model"
        self.conversation_session_name = "default"
        self.markdown_theme = None
        self.last_output = "some ai output"
        self.yolo = False
        self.plan_mode_active = False

        self.outputs = []
        self.exited = False
        self.badges = {}

        self.ui_config = UIConfig()

        self._cmds = BaseUICommands(self)

    def __getattr__(self, name):
        cmds = self.__dict__.get("_cmds")
        if cmds is None:
            raise AttributeError(name)
        for collaborator_attr in ("", "conversation", "models", "exec"):
            holder = getattr(cmds, collaborator_attr) if collaborator_attr else cmds
            if hasattr(holder, name):
                return getattr(holder, name)
        raise AttributeError(name)

    @property
    def effective_message_queue(self):
        parent = self.multi_ui_parent
        return parent.message_queue if parent is not None else self.message_queue

    def append_to_output(self, text, end="\n"):
        self.outputs.append(str(text) + end)

    def append_markdown(self, markdown_text):
        self.append_to_output(markdown_text)

    def append_answer(self, markdown_text):
        """The turn's answer; this stand-in lays nothing out in a column."""
        self.append_markdown(markdown_text)

    def invalidate_ui(self):
        pass

    def set_status_badge(self, key, text):
        """The display role's badge call; `None` takes that key's badge away."""
        self.badges[key] = text

    def on_exit(self):
        self.exited = True

    async def update_system_info(self):
        pass

    def _get_output_field_width(self):
        return 80

    def submit_message(self, prompt):
        self.submitted_prompt = prompt

    # `/btw`: the transcript-rendering half of the side-question contract that
    # `BaseUI` provides; a UI that shows a panel overrides these instead.
    begin_side_question = BaseUI.begin_side_question
    end_side_question = BaseUI.end_side_question
    fail_side_question = BaseUI.fail_side_question
    cancel_side_question = BaseUI.cancel_side_question


@pytest.fixture
def ui():
    return MockUI()


@pytest.fixture
def base_ui():
    """A concrete `BaseUI` on a real context, with its collaborators mocked."""
    ctx = Context(SharedContext(), "test", 0, "")
    llm_task = MagicMock(hook_manager=None, active_hook_manager=None)
    history_manager = MagicMock()
    return ConcreteUI(
        ctx=ctx,
        llm_task=llm_task,
        history_manager=history_manager,
    )
