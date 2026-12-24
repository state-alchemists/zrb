"""Driving an interactive chat session through the UI it assembles.

The one-shot path (`task/chat/running.py`, `run_non_interactive_session`) needs
no UI: it reads the UIs already attached and runs the inner task once. An
interactive session is the other shape — it builds a UI from the task's own
values, replays the stored conversation onto it, runs its loop and reads its
display back — so it lives beside the backends it chooses between. The task
asks `shared/session_presentation.py` for it rather than importing `ui/`.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from zrb.config.config import CFG
from zrb.llm.contracts.shared.feature_config import bound_session_ui
from zrb.llm.orchestration.custom_command.message_expansion import (
    expand_message,
    is_action_command,
)
from zrb.llm.orchestration.custom_command.resolver import (
    resolve_custom_commands,
    run_custom_command,
)
from zrb.llm.presentation.ui.assembly import assemble_ui
from zrb.util.attr import get_attr
from zrb.util.cli.style import stylize_muted

if TYPE_CHECKING:
    from zrb.context.any_context import AnyContext
    from zrb.llm.capabilities.history_manager.any_history_manager import (
        AnyHistoryManager,
    )
    from zrb.llm.contracts.types import UserContent
    from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.any_ui import AnyUI
    from zrb.llm.presentation.ui.base.ui import BaseUI


async def run_interactive_session(
    llm_chat_task: "LLMChatTask",
    *,
    ctx: "AnyContext",
    llm_task_core: "LLMTask",
    history_manager: "AnyHistoryManager",
    ui_commands: dict[str, list[str]],
    initial_message: str | None,
    initial_conversation_name: str,
    initial_yolo: "bool | frozenset[str]",
    initial_attachments: "list[UserContent]",
    enable_rewind: bool = False,
    snapshot_dir: str = "",
) -> object:
    """Run *llm_chat_task*'s session through the UI assembled for it.

    Returns the UI's last output, which is what the command line exits with.
    """
    custom_commands = resolve_custom_commands(llm_chat_task.custom_commands)
    initial_action, initial_message, reply = _split_initial_message(
        initial_message, custom_commands
    )
    uis = _create_factory_uis(
        llm_chat_task,
        ctx=ctx,
        llm_task_core=llm_task_core,
        history_manager=history_manager,
        ui_commands=ui_commands,
        initial_message=initial_message,
        initial_conversation_name=initial_conversation_name,
        initial_yolo=initial_yolo,
        initial_attachments=initial_attachments,
        custom_commands=custom_commands,
    )
    ui = assemble_ui(
        uis=uis,
        default_kwargs=_create_default_ui_kwargs(
            llm_chat_task,
            ctx=ctx,
            llm_task_core=llm_task_core,
            history_manager=history_manager,
            initial_message=initial_message,
            initial_conversation_name=initial_conversation_name,
            initial_yolo=initial_yolo,
            initial_attachments=initial_attachments,
            enable_rewind=enable_rewind,
            snapshot_dir=snapshot_dir,
            resolved_custom_commands=custom_commands,
        ),
        include_default_ui=llm_chat_task.include_default_ui,
        approval_channels=llm_chat_task.approval_channels,
    )
    if initial_conversation_name:
        replay_conversation(ui, history_manager, initial_conversation_name)
    reply = _run_initial_action(ui, initial_action, custom_commands, reply)
    if reply:
        ui.append_to_output(stylize_muted(f"\n  {reply}\n"))
    with bound_session_ui(_get_action_ui(ui)):
        await ui.run_async()
    ctx.xcom["__conversation_name__"] = llm_chat_task.get_ui_conversation_name(
        ui, initial_conversation_name
    )
    return ui.display.last_output


def replay_conversation(
    ui: "AnyUI", history_manager: "AnyHistoryManager", conversation_name: str
) -> None:
    """Put a stored conversation on screen; a missing one is not an error.

    The UI replays it through `replay_history`; a UI that does not override that
    writes a plain text dump.
    """
    if not conversation_name:
        return
    try:
        history = history_manager.load(conversation_name)
        if not history:
            return
        ui.display.replay_history(history)
    except FileNotFoundError:
        pass
    except Exception as e:
        CFG.LOGGER.warning(
            f"Failed to load history for session {conversation_name}: {e}"
        )


def _create_factory_uis(
    llm_chat_task: "LLMChatTask",
    *,
    ctx: "AnyContext",
    llm_task_core: "LLMTask",
    history_manager: "AnyHistoryManager",
    ui_commands: dict[str, list[str]],
    initial_message: str,
    initial_conversation_name: str,
    initial_yolo: "bool | frozenset[str]",
    initial_attachments: "list[UserContent]",
    custom_commands: "list[AnyCustomCommand]",
) -> "list[AnyUI]":
    """The task's own UIs plus every UI its factories build for this run."""
    uis = list(llm_chat_task.uis)
    for factory in llm_chat_task.ui_factories:
        factory_ui = factory(
            ctx=ctx,
            llm_task=llm_task_core,
            history_manager=history_manager,
            ui_commands=ui_commands,
            initial_message=initial_message,
            initial_conversation_name=initial_conversation_name,
            initial_yolo=initial_yolo,
            initial_attachments=initial_attachments,
            custom_commands=custom_commands,
        )
        uis.extend(factory_ui if isinstance(factory_ui, list) else [factory_ui])
    return uis


def _create_default_ui_kwargs(
    llm_chat_task: "LLMChatTask",
    *,
    ctx: "AnyContext",
    llm_task_core: "LLMTask",
    history_manager: "AnyHistoryManager",
    initial_message: str | None,
    initial_conversation_name: str,
    initial_yolo: "bool | frozenset[str]",
    initial_attachments: "list[UserContent]",
    enable_rewind: bool = False,
    snapshot_dir: str = "",
    resolved_custom_commands: "list[AnyCustomCommand] | None" = None,
) -> dict[str, Any]:
    """Build keyword arguments shared by all default UI constructor calls."""
    resolved_custom_model_names = (
        get_attr(ctx, llm_chat_task.custom_model_names, []) or []
    )
    if not isinstance(resolved_custom_model_names, list):
        resolved_custom_model_names = []

    if resolved_custom_commands is None:
        resolved_custom_commands = resolve_custom_commands(
            llm_chat_task.custom_commands
        )

    # Layer this run's yolo state and session name over the task's ui_config.
    ui_config = replace(
        llm_chat_task.ui_config,
        is_yolo=initial_yolo,
        conversation_session_name=initial_conversation_name,
    )

    return {
        "ctx": ctx,
        "output_lexer": None,  # resolved lazily to avoid early import
        "llm_task": llm_task_core,
        "history_manager": history_manager,
        "initial_message": initial_message,
        "initial_attachments": initial_attachments,
        "ui_config": ui_config,
        "triggers": llm_chat_task.triggers,
        "response_handlers": llm_chat_task.response_handlers,
        "tool_policies": llm_chat_task.tool_policies,
        "argument_formatters": llm_chat_task.argument_formatters,
        "markdown_theme": llm_chat_task.markdown_theme,
        "custom_commands": resolved_custom_commands,
        "model": llm_chat_task.get_model(ctx),
        "custom_model_names": resolved_custom_model_names,
        "enable_rewind": enable_rewind,
        "snapshot_dir": snapshot_dir,
    }


def _split_initial_message(
    initial_message: str | None, custom_commands: "list[AnyCustomCommand]"
) -> tuple[str, str, str | None]:
    """Split the first message into (action command, message, reply).

    An action may need the UI (`/photo` attaches to it), which does not exist
    yet, so it is returned to be run once the UI does.
    """
    if is_action_command(initial_message, custom_commands):
        return cast(str, initial_message), "", None
    message, reply = expand_message(initial_message, custom_commands)
    return "", message or "", reply


def _run_initial_action(
    ui: "AnyUI",
    action: str,
    custom_commands: "list[AnyCustomCommand]",
    reply: str | None,
) -> str | None:
    if not action:
        return reply
    outcome = run_custom_command(action, custom_commands, _get_action_ui(ui))
    return outcome.reply if outcome is not None else None


def _get_action_ui(ui: "AnyUI") -> "BaseUI":
    """The UI an action command acts on: a `MultiUI`'s main UI, else *ui*."""
    return cast("BaseUI", getattr(ui, "main_ui", None) or ui)
