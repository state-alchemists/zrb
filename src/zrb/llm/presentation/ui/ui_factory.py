"""Wrapping a UI class as an entry in `llm_chat.ui_factories`.

`create_ui_factory` builds the factory a task calls once per session: it merges
the session's command lists and initial values into a fresh `UIConfig`, so a
config shared between sessions is never written through. Choosing which UIs a
session runs, and combining several, is `assembly.py`'s.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from zrb.context.any_context import AnyContext
from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.presentation.ui.base.ui import BaseUI

if TYPE_CHECKING:
    from zrb.llm.orchestration.task.llm_task import LLMTask


def create_ui_factory(
    ui_class: type,
    ui_config: UIConfig | None = None,
    **extra_kwargs,
) -> Callable:
    """Wrap a UI class as an `llm_chat.ui_factories` entry.

    Args:
        ui_class: A `SimpleUI`, `EventDrivenUI` or `BaseUI` subclass, or any
            class taking the same constructor keywords. Not `MultiUI` or
            `BufferedUI`, which wrap other UIs.
        ui_config: Optional `UIConfig`; copied per invocation, so it is safe
            to share.
        **extra_kwargs: Passed to `ui_class` unchanged, for a subclass with
            constructor arguments of its own.

    Returns:
        A factory function compatible with `llm_chat.ui_factories`.

    Example:
        from zrb.llm.presentation.ui import create_ui_factory, UIConfig

        llm_chat.ui_factories = [
            create_ui_factory(
                MyUI, ui_config=UIConfig(assistant_name="MyBot"), bot=my_bot
            )
        ]
    """

    def create_ui(
        ctx: AnyContext,
        llm_task: LLMTask,
        history_manager: AnyHistoryManager,
        ui_commands: dict[str, list[str]],
        initial_message: str,
        initial_conversation_name: str,
        initial_yolo: bool,
        initial_attachments: list[Any],
        custom_commands: list[Any] | None = None,
    ) -> BaseUI:
        cfg = _create_session_config(
            ui_config, ui_commands, initial_yolo, initial_conversation_name
        )
        return ui_class(
            ctx=ctx,
            llm_task=llm_task,
            history_manager=history_manager,
            ui_config=cfg,
            initial_message=initial_message,
            initial_attachments=initial_attachments,
            custom_commands=custom_commands,
            **extra_kwargs,
        )

    return create_ui


def _create_session_config(
    ui_config: UIConfig | None,
    ui_commands: dict[str, list[str]],
    is_yolo: bool,
    conversation_session_name: str,
) -> UIConfig:
    cfg = ui_config or UIConfig.default()
    if ui_commands:
        cfg = cfg.merge_commands(ui_commands)
    else:
        # Copy: `ui_config` may be shared across invocations.
        cfg = dataclasses.replace(cfg)
    cfg.is_yolo = is_yolo
    cfg.conversation_session_name = conversation_session_name
    return cfg
