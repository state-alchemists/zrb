"""The slash-command entry points `BaseUI` publishes, forwarded to `commands`.

Each `handle_<x>_command` lives on the UI itself so a subclass can override one;
`command_table()` binds the UI's method, never the part's, so the override runs
(`test/architecture/test_command_dispatch_surface.py`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.base.commands import BaseUICommands


class BaseUICommandDelegators:
    """Forward each published command member to the part that implements it."""

    if TYPE_CHECKING:

        @property
        def commands(self) -> BaseUICommands: ...

    def classify_input(self, text: str) -> str:
        return self.commands.classify_input(text)

    def schedule_command(self, text: str, *, guarded: bool = True) -> None:
        self.commands.schedule_command(text, guarded=guarded)

    async def dispatch_command(self, text: str, *, guarded: bool = True) -> None:
        await self.commands.dispatch_command(text, guarded=guarded)

    def get_help_panel(
        self, art: str = "", header: str = "", max_commands: int | None = None
    ) -> Any:
        return self.commands.get_help_panel(art, header, max_commands)

    def print_help(self) -> None:
        self.commands.print_help()

    def get_help_text(self, width: int | None = None) -> str:
        return self.commands.get_help_text(width)

    def handle_exit_command(self, text: str) -> bool:
        return self.commands.conversation.handle_exit_command(text)

    def handle_info_command(self, text: str) -> bool:
        return self.commands.conversation.handle_info_command(text)

    def handle_save_command(self, text: str) -> bool:
        return self.commands.conversation.handle_save_command(text)

    def handle_load_command(self, text: str) -> bool:
        return self.commands.conversation.handle_load_command(text)

    def handle_rewind_command(self, text: str) -> bool:
        return self.commands.conversation.handle_rewind_command(text)

    def last_ai_response(self) -> str:
        return self.commands.conversation.last_ai_response()

    def write_text_to_file(self, path: str, content: str) -> None:
        self.commands.conversation.write_text_to_file(path, content)

    def copy_to_clipboard_and_report(self, content: str, success_message: str) -> None:
        self.commands.conversation.copy_to_clipboard_and_report(
            content, success_message
        )

    def handle_redirect_command(self, text: str) -> bool:
        return self.commands.conversation.handle_redirect_command(text)

    def handle_copy_command(self, text: str) -> bool:
        return self.commands.conversation.handle_copy_command(text)

    def is_clear_handled(self, text: str) -> bool:
        return self.commands.conversation.is_clear_handled(text)

    def handle_attach_command(self, text: str) -> bool:
        return self.commands.conversation.handle_attach_command(text)

    def submit_attachment(self, path: str) -> None:
        self.commands.conversation.submit_attachment(path)

    def apply_persona_for_session(self, name: str) -> None:
        self.commands.conversation.apply_persona_for_session(name)

    def toggle_yolo(self) -> None:
        self.commands.models.toggle_yolo()

    def handle_toggle_yolo(self, text: str) -> bool:
        return self.commands.models.handle_toggle_yolo(text)

    def toggle_sandbox(self) -> None:
        self.commands.models.toggle_sandbox()

    def handle_toggle_sandbox(self, text: str):
        return self.commands.models.handle_toggle_sandbox(text)

    def toggle_judge(self) -> None:
        self.commands.models.toggle_judge()

    def handle_toggle_judge(self, text: str):
        return self.commands.models.handle_toggle_judge(text)

    def toggle_plan(self) -> None:
        self.commands.models.toggle_plan()

    def handle_toggle_plan(self, text: str) -> bool:
        return self.commands.models.handle_toggle_plan(text)

    def current_cycle_mode(self) -> str:
        return self.commands.models.current_cycle_mode()

    def cycle_mode(self) -> None:
        self.commands.models.cycle_mode()

    def handle_set_model_command(self, text: str) -> bool:
        return self.commands.models.handle_set_model_command(text)

    def handle_set_command(self, text: str):
        return self.commands.models.handle_set_command(text)

    def handle_exec_command(self, text: str) -> bool:
        return self.commands.exec.handle_exec_command(text)

    async def run_shell_command(self, cmd: str) -> None:
        await self.commands.run_shell_command(cmd)

    def handle_btw_command(self, text: str) -> bool:
        return self.commands.exec.handle_btw_command(text)

    async def stream_btw_response(self, llm_task: LLMTask, question: str) -> None:
        await self.commands.stream_btw_response(llm_task, question)

    def handle_custom_command(self, text: str) -> bool:
        return self.commands.exec.handle_custom_command(text)
