"""The plain session fields a `BaseUI` exposes, each with its accessor.

Every field has a default here, so the mixin owns all state it reads.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from zrb.llm.contracts.types import Model


class UISessionStateMixin:
    """Models, mode flags, system info and run handles of one chat session."""

    _small_model: Model | str | None = None
    _multimodal_model: Model | str | None = None
    _plan_mode_active: bool = False
    # Kept on the session rather than written into `CFG`: the config is the
    # deployment's, shared by every session in this process.
    _sandbox_override: bool | None = None
    # What the live run was given explicitly, published by the runner so the
    # status bar can answer without the run's context variables.
    _sandbox_run_policy: bool | None = None
    _judge_override: bool | None = None
    _git_info: str = "Checking..."
    _system_info_task: asyncio.Task | None = None
    _running_llm_task: asyncio.Task | None = None
    _active_run_context: Any = None
    _process_messages_task: asyncio.Task | None = None
    _last_result_data: str | None = None

    @property
    def small_model(self) -> Model | str | None:
        """Get the current small model."""
        return self._small_model

    @small_model.setter
    def small_model(self, value: Model | str | None):
        """Set the small model."""
        self._small_model = value

    @property
    def multimodal_model(self) -> Model | str | None:
        """Get the current multimodal model."""
        return self._multimodal_model

    @multimodal_model.setter
    def multimodal_model(self, value: Model | str | None):
        """Set the multimodal model."""
        self._multimodal_model = value

    @property
    def plan_mode_active(self) -> bool:
        """Whether plan mode is currently active."""
        return self._plan_mode_active

    @plan_mode_active.setter
    def plan_mode_active(self, value: bool):
        self._plan_mode_active = value

    @property
    def sandbox_override(self) -> bool | None:
        """This session's `/sandbox` choice, or None while `CFG` decides."""
        return self._sandbox_override

    @sandbox_override.setter
    def sandbox_override(self, value: bool | None):
        self._sandbox_override = value

    @property
    def sandbox_run_policy(self) -> bool | None:
        """The live run's explicit containment, or None while none is bound."""
        return self._sandbox_run_policy

    @sandbox_run_policy.setter
    def sandbox_run_policy(self, value: bool | None):
        self._sandbox_run_policy = value

    @property
    def judge_override(self) -> bool | None:
        """This session's `/judge` choice, or None while `CFG` decides."""
        return self._judge_override

    @judge_override.setter
    def judge_override(self, value: bool | None):
        self._judge_override = value

    @property
    def git_info(self) -> str:
        """The git branch/status shown in the system-info status line."""
        return self._git_info

    @git_info.setter
    def git_info(self, value: str):
        self._git_info = value

    @property
    def system_info_task(self) -> "asyncio.Task | None":
        """The task running `update_system_info_loop`, if started."""
        return self._system_info_task

    @system_info_task.setter
    def system_info_task(self, value: "asyncio.Task | None"):
        self._system_info_task = value

    @property
    def running_llm_task(self) -> "asyncio.Task | None":
        """The task currently executing a turn from the message queue, if any."""
        return self._running_llm_task

    @running_llm_task.setter
    def running_llm_task(self, value: "asyncio.Task | None"):
        self._running_llm_task = value

    @property
    def active_run_context(self) -> Any:
        """The live pydantic-ai `RunContext` of the streaming turn, or None.

        `submit_user_message` uses it to steer a message into the live turn.
        """
        return self._active_run_context

    @active_run_context.setter
    def active_run_context(self, ctx: Any) -> None:
        self._active_run_context = ctx

    @property
    def process_messages_task(self) -> "asyncio.Task | None":
        """The task running `process_messages_loop`, if started."""
        return self._process_messages_task

    @process_messages_task.setter
    def process_messages_task(self, value: "asyncio.Task | None"):
        self._process_messages_task = value

    @property
    def last_result_data(self) -> "str | None":
        """The raw last-turn result, or None before any turn has completed."""
        return self._last_result_data

    @last_result_data.setter
    def last_result_data(self, value: "str | None") -> None:
        self._last_result_data = value
