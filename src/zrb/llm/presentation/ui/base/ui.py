"""Abstract base class for every chat UI in zrb.

Owns conversation state that all concrete UIs share: history manager,
snapshot manager, message queue, confirmation queue, attachments, system
info, the status-bar state (composed via `BaseUIStatusBar`), hook
execution, and the slash-command dispatch (composed via `BaseUICommands`).
The members a backend overrides to draw and read are in `backend_hooks_mixin.py`.
Concrete subclasses pick a rendering layer:

  default/ui.py              - prompt-toolkit TUI (the `zrb llm chat` default)
  simple_ui_base.py          - bring-your-own print/input (for headless callers)
  fallback/std_ui.py         - stdout streaming (e.g. CI / non-interactive)
  multi/multi_ui.py          - fan-out to multiple UIs at once
  runner/chat/http_ui.py     - SSE-streamed UI for the web chat endpoint

For how slash commands are dispatched, see `commands.py`. For how a
single chat turn flows from CLI down through this class, see
docs/llm/llm-chat-lifecycle.md.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterable, Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from zrb.context.any_context import AnyContext
from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.snapshot.manager import SnapshotManager, get_rewind_retention
from zrb.llm.capabilities.tool_call import (
    ArgumentFormatter,
    ResponseHandler,
    ToolCallHandler,
    ToolPolicy,
    default_response_handler,
)
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.input_source import (
    KEYBOARD_INPUT,
    InputProvenance,
)
from zrb.llm.contracts.util.spoken import shown_text
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.presentation.ui.any_ui import AnyUI
from zrb.llm.presentation.ui.any_ui.display import AnyUIDisplay
from zrb.llm.presentation.ui.base.backend_hooks_mixin import UIBackendHooksMixin
from zrb.llm.presentation.ui.base.command_aliases import create_alias_property
from zrb.llm.presentation.ui.base.commands import BaseUICommands
from zrb.llm.presentation.ui.base.confirmation_state import BaseUIConfirmationState
from zrb.llm.presentation.ui.base.display import BaseUIDisplay
from zrb.llm.presentation.ui.base.message_queue import (
    MessageQueue,
    QueuedMessage,
)
from zrb.llm.presentation.ui.base.messaging import BaseUIMessaging
from zrb.llm.presentation.ui.base.persona_state import BaseUIPersonaState
from zrb.llm.presentation.ui.base.queue_delivery import DeliveryReport
from zrb.llm.presentation.ui.base.replay import BaseUIReplay
from zrb.llm.presentation.ui.base.session_state_mixin import UISessionStateMixin
from zrb.llm.presentation.ui.base.status_bar import BaseUIStatusBar, RunningTool
from zrb.llm.presentation.ui.base.system_info import BaseUISystemInfo
from zrb.llm.presentation.ui.base.triggers import BaseUITriggers
from zrb.llm.presentation.ui.base.usage import BaseUIUsage
from zrb.llm.presentation.ui.fallback.echo_broadcast import broadcast_echo
from zrb.llm.presentation.ui.fallback.resolution import create_combined_ui
from zrb.llm.presentation.ui.fallback.state_defaults import UIStateDefaultsMixin
from zrb.llm.presentation.ui.turn_execution import run_turn
from zrb.llm.presentation.ui.turn_hooks import get_turn_hook_manager
from zrb.task.any_task import AnyTask
from zrb.util.string.name import get_random_name
from zrb.xcom.xcom import Xcom

InputSource = InputProvenance | None

if TYPE_CHECKING:
    from rich.theme import Theme

    from zrb.llm.contracts.types import (
        Model,
        RequestUsage,
        RunUsage,
        ToolApproved,
        ToolCallPart,
        ToolDenied,
        UserContent,
    )
    from zrb.llm.orchestration.task.llm_task import LLMTask

logger = logging.getLogger(__name__)


class BaseUI(
    UIBackendHooksMixin,
    UISessionStateMixin,
    UIStateDefaultsMixin,
    AnyUI,
):
    """The chat session itself, minus how it draws.

    `BaseUI` runs the message loop, slash-command dispatch, tool approvals,
    history and model switching. A subclass supplies rendering and input for
    one backend — a terminal, Telegram, a websocket, a test double — and
    inherits the rest.

    Override `append_to_output` and `ask_user`; `run_interactive_command`
    and `run_async` as the backend needs. `SimpleUI` (blocking input) and
    `EventDrivenUI` (callback input) are smaller entry points that already
    implement `run_async`. Register with `create_ui_factory(MyUI)`; see
    `docs/llm/llm-custom-ui.md`.

    Example:
        A backend that reads and writes one line at a time::

            class MyUI(BaseUI):
                def append_to_output(
                    self, *values, sep=" ", end="\\n", kind="text", **kwargs
                ):
                    print(sep.join(str(v) for v in values), end=end)

                async def ask_user(self, prompt, output_to_parent="", agent_id=None) -> str:
                    if prompt:
                        print(prompt, end="", flush=True)
                    return await asyncio.to_thread(input)

                async def run_interactive_command(self, cmd, shell=False):
                    proc = await asyncio.create_subprocess_shell(cmd)
                    await proc.wait()

                async def run_async(self):
                    self.process_messages_task = asyncio.create_task(
                        self.process_messages_loop()
                    )
                    if self.initial_message:
                        self.submit_user_message(self.llm_task, self.initial_message)
                    try:
                        while True:
                            await asyncio.sleep(CFG.LLM_UI_STATUS_INTERVAL / 1000)
                    except asyncio.CancelledError:
                        pass
                    finally:
                        self.process_messages_task.cancel()
    """

    def __init__(
        self,
        ctx: AnyContext,
        llm_task: LLMTask,
        history_manager: AnyHistoryManager,
        initial_message: Any = "",
        initial_attachments: "list[UserContent] | None" = None,
        ui_config: UIConfig | None = None,
        triggers: list[Callable[[], AsyncIterable[Any]]] | None = None,
        response_handlers: list[ResponseHandler] | None = None,
        tool_policies: list[ToolPolicy] | None = None,
        argument_formatters: list[ArgumentFormatter] | None = None,
        markdown_theme: "Theme | None" = None,
        custom_commands: list[AnyCustomCommand] | None = None,
        model: "Model | str | None" = None,
        enable_rewind: bool = False,
        snapshot_dir: str = "",
    ):
        self._ui_config = ui_config or UIConfig()
        self._ctx = ctx
        self.llm_task = llm_task
        self.model = model
        self._history_manager = history_manager
        self._initial_message = initial_message
        self._markdown_theme = markdown_theme
        self._assistant_name = self._ui_config.assistant_name
        self._conversation_session_name = (
            self._ui_config.conversation_session_name or get_random_name()
        )
        # Per-instance fallback so ad-hoc UIs never share an xcom slot.
        self._yolo_xcom_key = self._ui_config.yolo_xcom_key or f"_yolo_{id(self)}"
        self._triggers = list(triggers or [])
        self._custom_commands = list(custom_commands or [])
        self._pending_attachments: list["UserContent"] = list(initial_attachments or [])
        self._init_runtime_state()
        self._init_tool_handling(tool_policies, argument_formatters, response_handlers)
        self._snapshot_manager = self._create_snapshot_manager(
            enable_rewind, snapshot_dir
        )
        self._init_parts()
        if self._ui_config.is_yolo:
            self.yolo = self._ui_config.is_yolo

    exit_commands = create_alias_property("exit", "exit")
    info_commands = create_alias_property("info", "info/help")
    save_commands = create_alias_property("save", "save")
    load_commands = create_alias_property("load", "load")
    attach_commands = create_alias_property("attach", "attach")
    redirect_output_commands = create_alias_property(
        "redirect_output", "redirect output"
    )
    yolo_toggle_commands = create_alias_property("yolo_toggle", "yolo toggle")
    sandbox_commands = create_alias_property("sandbox", "sandbox toggle")
    judge_commands = create_alias_property("judge", "judge toggle")
    set_model_commands = create_alias_property("set_model", "set model")
    set_commands = create_alias_property("set", "set")
    exec_commands = create_alias_property("exec", "exec")
    summarize_commands = create_alias_property("summarize", "summarize")
    btw_commands = create_alias_property("btw", "`/btw` (side-question)")
    plan_commands = create_alias_property("plan", "plan-mode-toggle")
    rewind_commands = create_alias_property("rewind", "rewind/snapshot")
    copy_commands = create_alias_property("copy", "copy-transcript")
    clear_commands = create_alias_property("clear", "clear-session")

    @property
    def ctx(self) -> AnyContext:
        """Get the context for this UI."""
        return self._ctx

    @property
    def assistant_name(self) -> str:
        """Get the assistant name."""
        return self._assistant_name

    @property
    def ui_config(self) -> UIConfig:
        """The command names and UI behavior flags this UI was built with."""
        return self._ui_config

    @property
    def initial_message(self) -> Any:
        """Get the initial message."""
        return self._initial_message

    @property
    def markdown_theme(self) -> Any:
        """Rich theme for rendering the assistant's markdown."""
        return self._markdown_theme

    @property
    def history_manager(self) -> AnyHistoryManager:
        """The conversation history manager."""
        return self._history_manager

    @property
    def snapshot_manager(self) -> "SnapshotManager | None":
        """The snapshot manager, or None when rewind is off."""
        return self._snapshot_manager

    @property
    def conversation_session_name(self) -> str:
        """Get the conversation session name."""
        return self._conversation_session_name

    @conversation_session_name.setter
    def conversation_session_name(self, value: str):
        """Set the conversation session name."""
        self._conversation_session_name = value

    @property
    def triggers(self) -> list[Callable[[], AsyncIterable[Any]]]:
        return self._triggers

    @triggers.setter
    def triggers(self, value: list[Callable[[], AsyncIterable[Any]]]):
        self._triggers = value

    @property
    def custom_commands(self) -> list[AnyCustomCommand]:
        """Get the list of custom commands."""
        return self._custom_commands

    @custom_commands.setter
    def custom_commands(self, value) -> None:
        self._custom_commands = value

    @property
    def pending_attachments(self) -> list[Any]:
        """Attachments queued for the next turn."""
        return self._pending_attachments

    def take_pending_attachments(self) -> "list[UserContent]":
        """Return and clear this UI's pending attachments."""
        attachments = list(self._pending_attachments)
        self._pending_attachments.clear()
        return attachments

    @property
    def tool_call_handler(self) -> Any:
        """Get the tool call handler for this UI."""
        return self._tool_call_handler

    @property
    def yolo(self) -> bool | frozenset:
        if self._yolo_xcom_key not in self._ctx.xcom:
            return False
        return self._ctx.xcom[self._yolo_xcom_key].get(False)

    @yolo.setter
    def yolo(self, value: bool | frozenset):
        if self._yolo_xcom_key not in self._ctx.xcom:
            self._ctx.xcom[self._yolo_xcom_key] = Xcom()
        self._ctx.xcom[self._yolo_xcom_key].set(value)

    @property
    def cwd(self) -> str:
        """The working directory shown in the system-info status line."""
        return self._cwd

    @cwd.setter
    def cwd(self, value: str):
        self._cwd = value

    @property
    def background_tasks(self) -> "set[asyncio.Task]":
        """Tasks kept referenced so the event loop does not drop them."""
        return self._background_tasks

    @property
    def hook_tasks(self) -> "set[asyncio.Task]":
        """The fire-and-forget hook tasks still running (`execute_hook`)."""
        return self._hook_tasks

    @property
    def trigger_tasks(self) -> "list[asyncio.Task]":
        """Tasks running each configured trigger's loop."""
        return self._trigger_tasks

    @trigger_tasks.setter
    def trigger_tasks(self, value: "list[asyncio.Task]"):
        self._trigger_tasks = value

    @property
    def is_turn_running(self) -> bool:
        """Whether this UI, or its `MultiUI` parent, is running a turn."""
        running = self._running_llm_task
        if running is not None and not running.done():
            return True
        parent = self.multi_ui_parent
        return parent is not None and parent.is_turn_running

    @property
    def is_thinking(self) -> bool:
        """Whether the assistant is currently producing a response."""
        return self._uidefaults_is_thinking

    @is_thinking.setter
    def is_thinking(self, value: bool) -> None:
        self._uidefaults_is_thinking = value
        if value:
            self._base_status_bar.start_working()
        else:
            self._base_status_bar.stop_working()

    def set_thinking(self, value: bool, repaint: bool = True) -> None:
        """Mark the turn as thinking, or done, and repaint.

        *repaint* is ``False`` from the end of a turn, where the caller paints
        once after refreshing the system info, so the status bar is never shown
        with a stale line. `MultiUI` answers this across its children.
        """
        self.is_thinking = value
        if repaint:
            self.display.invalidate_ui()

    @property
    def status_bar(self) -> BaseUIStatusBar:
        """The status bar's own state: working timer, running tool, badges."""
        return self._base_status_bar

    @property
    def working_started_at(self) -> float | None:
        """`time.monotonic()` when the current working period began."""
        return self._base_status_bar.working_started_at

    @property
    def running_tool(self) -> "RunningTool | None":
        """The most recently started tool call still executing, or None."""
        return self._base_status_bar.running_tool

    def start_tool_call(self, tool_name: str, tool_call_id: str) -> None:
        """Record the start of `tool_name`'s execution for the status bar."""
        self._base_status_bar.start_tool_call(tool_name, tool_call_id)

    def end_tool_call(self, tool_call_id: str | None = None) -> None:
        """Forget the finished call `tool_call_id`; ``None`` clears all."""
        self._base_status_bar.end_tool_call(tool_call_id)

    def set_status_badge(self, key: str, text: str | None) -> None:
        self._base_status_bar.set_badge(key, text)
        self.display.invalidate_ui()

    @property
    def status_badges(self) -> tuple[str, ...]:
        """The badges `set_status_badge` shows, in the order first set."""
        return self._base_status_bar.badges

    async def stream_ai_response(
        self,
        llm_task: LLMTask,
        user_message: str,
        attachments: "list[UserContent] | None" = None,
    ):
        """Run one turn and settle its answer — see `run_turn`."""
        try:
            await run_turn(self, llm_task, user_message, attachments)
        finally:
            # The queue job sets this handle, but a turn may run without a job.
            self._running_llm_task = None

    def cancel_current_turn(self, reason: str, flush: bool = True) -> None:
        """Release pending confirmations, cancel the turn and fire `Stop`.

        A `MultiUI` child delegates to its parent, which runs the turn. *flush*
        reaches `cancel_pending_confirmations`: an exit passes `False`, because
        replaying buffered output into a transcript being torn down is work
        nobody will read.
        """
        running = self._running_llm_task
        if running is None or running.done():
            parent = self.multi_ui_parent
            if parent is not None:
                parent.cancel_current_turn(reason, flush=flush)
            else:
                self.cancel_pending_confirmations(flush=flush)
            return
        self.cancel_pending_confirmations(flush=flush)
        running.cancel()
        # The task stays not-`done()` while the cancel unwinds, so a repeat Esc
        # reaches here with the same object; one turn leaves one event line.
        first_announcement = running is not self._announced_cancel_task
        self._announced_cancel_task = running
        self.execute_hook(
            HookEvent.STOP,
            {
                "reason": reason,
                "session": self.conversation_session_name,
                # No completed transcript exists, so the reviewer stays out and a
                # log-only hook writes the event line.
                **({"turn_cancelled": True} if first_announcement else {}),
            },
        )

    async def confirm_tool_execution(
        self,
        call: "ToolCallPart",
    ) -> "ToolApproved | ToolDenied | None":
        # The ambient UI (e.g. a sub-agent's BufferedUI), not the captured main UI.
        ui = create_combined_ui(get_current_ui() or self, fallback=self)
        return await self._tool_call_handler.handle(ui, call)

    def execute_hook(
        self,
        event: HookEvent,
        event_data: Any,
        manager: HookManager | None = None,
        **kwargs,
    ) -> None:
        """Fire hooks from a sync or async context, through *manager*
        (default: the one this UI's turns run with)."""
        effective = manager or get_turn_hook_manager(self.llm_task)
        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(
                effective.execute_hooks(event, event_data, **kwargs)
            )
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
            self._hook_tasks.add(task)
            task.add_done_callback(self._hook_tasks.discard)

        except RuntimeError:
            # Sync context: Runner restores the thread's previous loop state on
            # close, so no closed loop is left installed as the default.
            with asyncio.Runner() as runner:
                runner.run(effective.execute_hooks(event, event_data, **kwargs))

    async def execute_hook_blocking(
        self, event: HookEvent, event_data: Any, **kwargs
    ) -> list:
        """Run hooks and await their results, for a blocking decision."""
        manager = get_turn_hook_manager(self.llm_task)
        return await manager.execute_hooks(event, event_data, **kwargs)

    async def drain_hook_tasks(self, timeout: float) -> None:
        """Give running hook tasks *timeout* seconds to finish, then cancel.

        A Stop hook fired on exit is still running at teardown.
        """
        pending = [task for task in self._hook_tasks if not task.done()]
        if not pending:
            return
        _, unfinished = await asyncio.wait(pending, timeout=timeout)
        for task in unfinished:
            logger.warning("A hook was still running at exit; cancelling it.")
            task.cancel()

    async def trigger_loop(
        self, trigger_factory: Callable[[], AsyncIterable[Any]]
    ) -> None:
        """Submit a user turn for every item *trigger_factory* yields."""
        await self._base_triggers.trigger_loop(trigger_factory)

    def accumulate_usage(
        self, usage: "RunUsage", context_usage: "RequestUsage | None" = None
    ) -> None:
        """Fold one run's usage into session totals and refresh context size."""
        self.usage.accumulate(usage, context_usage)

    def reset_context_usage(self) -> None:
        """Hide the now-stale context size after history is compacted."""
        self.usage.reset_context()

    @property
    def message_queue(self) -> Any:
        """The pending-message queue."""
        return self._base_messaging.message_queue

    @property
    def effective_message_queue(self) -> MessageQueue:
        """The queue submissions land on: the `MultiUI` parent's, else own."""
        return self._base_messaging.effective_message_queue

    async def wait_for_queued_message(self) -> None:
        """Return when a queued message is ready to deliver; see `AnyUIInput`."""
        await self.effective_message_queue.wait_for_a_ready_item()

    def has_queued_message(self) -> bool:
        """Whether the user's words are waiting for a turn to read them."""
        return bool(self.effective_message_queue.pending())

    @property
    def queued_message_count(self) -> int:
        """Messages waiting for the current turn to finish."""
        return self._base_messaging.queued_message_count

    async def process_messages_loop(self):
        """Process jobs from queue, ensuring only one job runs at a time."""
        await self._base_messaging.process_messages_loop()

    def submit_user_message(
        self,
        llm_task: AnyTask,
        user_message: str,
        source: InputSource = KEYBOARD_INPUT,
    ) -> None:
        """Queue *user_message* for `llm_task`; prefer `submit_message` for
        this UI's own current task."""
        self._base_messaging.submit_user_message(llm_task, user_message, source)

    def submit_message(
        self, user_message: str, source: InputSource = KEYBOARD_INPUT
    ) -> None:
        """Queue *user_message* for the next turn (Ctrl+G sends it sooner)."""
        self._base_messaging.submit_message(user_message, source)

    def withdraw_message(self, user_message: str, source: InputSource) -> None:
        """Drop the queued message `submit_message` was given, if still waiting."""
        self._base_messaging.withdraw_message(user_message, source)

    def submit_message_now(
        self,
        user_message: str,
        source: InputSource = None,
        may_interrupt: bool = True,
        move_shell: bool | None = None,
    ) -> DeliveryReport:
        """Send this message promptly without flushing other queued drafts."""
        return self._base_messaging.submit_message_now(
            user_message,
            source,
            may_interrupt=may_interrupt,
            move_shell=move_shell,
        )

    def send_queued_messages_now(
        self,
        may_interrupt: bool = True,
        only_ready: bool = False,
        immediate_entry: QueuedMessage | None = None,
        move_shell: bool | None = None,
    ) -> DeliveryReport:
        """Deliver queued messages into the running turn; see `queue_delivery`."""
        return self._base_messaging.send_queued_messages_now(
            may_interrupt=may_interrupt,
            only_ready=only_ready,
            immediate_entry=immediate_entry,
            move_shell=move_shell,
        )

    def deliver_queued_messages_early(self) -> DeliveryReport:
        """Hand the ready queued messages to the running turn at a checkpoint."""
        return self._base_messaging.deliver_queued_messages_early()

    def edit_queued_message(self, entry: QueuedMessage, new_text: str) -> bool:
        """Replace a still-queued message's text and redraw its echoes.

        Returns ``False`` when its turn already started.
        """
        queue = self.effective_message_queue
        if not queue.contains(entry):
            return False
        entry.text = new_text.strip()
        broadcast_echo(self, lambda ui: ui.display.redraw_echo(entry))
        return True

    def delete_queued_message(self, entry: QueuedMessage) -> None:
        """Drop a still-queued message and remove its echo from every UI."""
        self._base_messaging.delete_queued_message(entry)

    def submit_answer(self, text: str) -> None:
        """Answer the pending prompt with *text*, else submit it as a message."""
        self.submit_message(text)

    def insert_input_text(self, text: str) -> None:
        """Insert *text* at the input cursor; without an input box, submit it."""
        self.submit_message(text)

    @property
    def is_waiting_for_answer(self) -> bool:
        """Whether a tool approval or a question is waiting. ``False`` here."""
        return False

    @property
    def pending_answer_since(self) -> float | None:
        """`time.monotonic()` when the pending prompt appeared, or None."""
        return None

    def is_prompt_answered_since(self, asked_at: float) -> bool:
        """Whether the first prompt asked at or after *asked_at* (monotonic)
        has been answered or cancelled. ``False`` when unknown."""
        return False

    @property
    def is_waiting_for_choice(self) -> bool:
        """Whether the pending prompt is a multiple-choice question rather
        than a tool approval."""
        return False

    @property
    def display(self) -> AnyUIDisplay:
        """What this UI writes: output, answers, block markers, echo spans."""
        return self._base_display

    @property
    def replay(self) -> BaseUIReplay:
        """The history-replay renderer, which writes through `display`."""
        return self._base_replay

    def replay_history(self, messages: list) -> None:
        """Render a resumed conversation, then let a subclass add to that.

        The delegator stays on the host as well as on the display part because
        a UI that seeds its input recall from the loaded turns overrides this
        and calls `super()`; that call must land here, not on the fallback next
        in MRO, which writes the whole transcript as plain text.
        """
        self._base_replay.replay_history(messages)

    @property
    def commands(self) -> BaseUICommands:
        """The slash-command dispatcher; extend via `commands.command_table()`."""
        return self._base_commands

    def classify_input(self, text: str) -> str:
        return self._base_commands.classify_input(text)

    def schedule_command(self, text: str, *, guarded: bool = True) -> None:
        self._base_commands.schedule_command(text, guarded=guarded)

    async def dispatch_command(self, text: str, *, guarded: bool = True) -> None:
        await self._base_commands.dispatch_command(text, guarded=guarded)

    def get_help_panel(
        self, art: str = "", header: str = "", max_commands: int | None = None
    ) -> Any:
        return self._base_commands.get_help_panel(art, header, max_commands)

    def print_help(self) -> None:
        self._base_commands.print_help()

    def get_help_text(self, width: int | None = None) -> str:
        return self._base_commands.get_help_text(width)

    def handle_exit_command(self, text: str) -> bool:
        return self._conversation.handle_exit_command(text)

    def handle_info_command(self, text: str) -> bool:
        return self._conversation.handle_info_command(text)

    def handle_save_command(self, text: str) -> bool:
        return self._conversation.handle_save_command(text)

    def handle_load_command(self, text: str) -> bool:
        return self._conversation.handle_load_command(text)

    def handle_rewind_command(self, text: str) -> bool:
        return self._conversation.handle_rewind_command(text)

    def last_ai_response(self) -> str:
        return self._conversation.last_ai_response()

    def write_text_to_file(self, path: str, content: str) -> None:
        self._conversation.write_text_to_file(path, content)

    def copy_to_clipboard_and_report(self, content: str, success_message: str) -> None:
        self._conversation.copy_to_clipboard_and_report(content, success_message)

    def handle_redirect_command(self, text: str) -> bool:
        return self._conversation.handle_redirect_command(text)

    def handle_copy_command(self, text: str) -> bool:
        return self._conversation.handle_copy_command(text)

    def is_clear_handled(self, text: str) -> bool:
        return self._conversation.is_clear_handled(text)

    def handle_attach_command(self, text: str) -> bool:
        return self._conversation.handle_attach_command(text)

    def submit_attachment(self, path: str) -> None:
        self._conversation.submit_attachment(path)

    def apply_persona_for_session(self, name: str) -> None:
        self._conversation.apply_persona_for_session(name)

    def toggle_yolo(self) -> None:
        self.models.toggle_yolo()

    def handle_toggle_yolo(self, text: str) -> bool:
        return self.models.handle_toggle_yolo(text)

    def toggle_sandbox(self) -> None:
        self.models.toggle_sandbox()

    def handle_toggle_sandbox(self, text: str):
        return self.models.handle_toggle_sandbox(text)

    def toggle_judge(self) -> None:
        self.models.toggle_judge()

    def handle_toggle_judge(self, text: str):
        return self.models.handle_toggle_judge(text)

    def toggle_plan(self) -> None:
        self.models.toggle_plan()

    def handle_toggle_plan(self, text: str) -> bool:
        return self.models.handle_toggle_plan(text)

    def current_cycle_mode(self) -> str:
        return self.models.current_cycle_mode()

    def cycle_mode(self) -> None:
        self.models.cycle_mode()

    def handle_set_model_command(self, text: str) -> bool:
        return self.models.handle_set_model_command(text)

    def handle_set_command(self, text: str):
        return self.models.handle_set_command(text)

    def handle_exec_command(self, text: str) -> bool:
        return self._exec.handle_exec_command(text)

    async def run_shell_command(self, cmd: str) -> None:
        await self._base_commands.run_shell_command(cmd)

    def handle_btw_command(self, text: str) -> bool:
        return self._exec.handle_btw_command(text)

    async def stream_btw_response(self, llm_task: LLMTask, question: str) -> None:
        await self._base_commands.stream_btw_response(llm_task, question)

    def end_side_question(self, answer: str, request: object | None = None) -> None:
        """[OPTIONAL] Show the answer. Default: render it into the transcript."""
        timestamp = datetime.now().strftime("%H:%M")
        self.append_to_output(f"\n🤖 {timestamp} >>\n")
        self.append_to_output("\n")
        # A side answer is a screen: history is not involved, and the markers
        # belong to the ear alone. It is run prose, so it takes the column the
        # run's lines stream at.
        self.display.append_answer(shown_text(answer))

    def handle_custom_command(self, text: str) -> bool:
        return self._exec.handle_custom_command(text)

    async def update_system_info(self) -> None:
        await self._base_system_info.update_system_info()

    def get_cwd_display(self) -> str:
        return self._base_system_info.get_cwd_display()

    async def get_git_info(self) -> tuple[str, str]:
        return await self._base_system_info.get_git_info()

    async def update_system_info_loop(self) -> None:
        await self._base_system_info.update_system_info_loop()

    def _init_runtime_state(self) -> None:
        self._announced_cancel_task: asyncio.Task | None = None
        self.shell_cut_signal = None  # the turn's cut signal, set by the runner
        self._trigger_tasks: list[asyncio.Task] = []
        self._cwd = os.getcwd()
        # Strong references so fire-and-forget tasks aren't GC'd mid-run.
        self._background_tasks: set[asyncio.Task] = set()
        # Subset that teardown drains instead of cancelling.
        self._hook_tasks: set[asyncio.Task] = set()

    def _init_tool_handling(
        self,
        tool_policies: list[ToolPolicy] | None,
        argument_formatters: list[ArgumentFormatter] | None,
        response_handlers: list[ResponseHandler] | None,
    ) -> None:
        self._tool_call_handler = ToolCallHandler(
            tool_policies=list(tool_policies or []),
            argument_formatters=list(argument_formatters or []),
            response_handlers=list(response_handlers or [])
            + [default_response_handler],
        )
        self.confirmation = BaseUIConfirmationState()

    def _create_snapshot_manager(
        self, enable_rewind: bool, snapshot_dir: str
    ) -> SnapshotManager | None:
        if not (enable_rewind and snapshot_dir and self._conversation_session_name):
            return None
        return SnapshotManager(
            snapshot_dir=snapshot_dir,
            # Read at each operation, so rewind follows `/load` and `/save`.
            session_name=lambda: self._conversation_session_name,
            workdir=self._cwd,
            retention_seconds=get_rewind_retention(),
        )

    def _init_parts(self) -> None:
        self.persona = BaseUIPersonaState()
        self.usage = BaseUIUsage()
        self._base_triggers = BaseUITriggers(self)
        self._base_messaging = BaseUIMessaging(self)
        self._base_status_bar = BaseUIStatusBar()
        self._base_commands = BaseUICommands(self)
        self._conversation = self.conversation = self._base_commands.conversation
        self.models = self._base_commands.models
        self._exec = self._base_commands.exec
        self._base_replay = BaseUIReplay(self)
        self._base_display = BaseUIDisplay(self)
        self._base_system_info = BaseUISystemInfo(self)
