"""The configuration an `LLMChatTask` exposes as properties."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.attr.type import BoolAttr, StrAttr, StrListAttr
from zrb.context.any_context import AnyContext
from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.prompt.manager import PromptManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.orchestration.task.shared_getters import create_default_prompt_manager
from zrb.llm.orchestration.task.surface_mixin import LLMTaskSurfaceMixin

if TYPE_CHECKING:
    from rich.theme import Theme

    from zrb.llm.contracts.types import (
        AbstractCapability,
        Model,
        ModelSettings,
        UserContent,
    )


class ChatConfigMixin(LLMTaskSurfaceMixin):
    """Read accessors, and the few validated setters, over a chat task's settings.

    Holds only state `_init_chat_config` and `LLMTaskSurfaceMixin` set, so it
    reads nothing from the task it is mixed into.
    """

    @property
    def prompt_manager(self) -> PromptManager:
        """The `PromptManager` composing this task's system prompt."""
        return self._prompt_manager

    @prompt_manager.setter
    def prompt_manager(self, value: PromptManager) -> None:
        if not isinstance(value, PromptManager):
            raise TypeError(
                f"{self._surface_owner_name}.prompt_manager must be a PromptManager, "
                f"got {type(value).__name__}."
            )
        self._prompt_manager = value

    @property
    def llm_limiter(self) -> "LLMLimiter | None":
        """Rate and token limiter throttling requests; None uses the shared default."""
        return self._llm_limiter

    @llm_limiter.setter
    def llm_limiter(self, value: "LLMLimiter | None") -> None:
        """Replace the rate/token limiter, or None to use the shared default."""
        if value is not None and not isinstance(value, LLMLimiter):
            raise TypeError(
                f"{self._surface_owner_name}.llm_limiter must be an LLMLimiter or None, "
                f"got {type(value).__name__}."
            )
        self._llm_limiter = value

    @property
    def history_manager(self) -> AnyHistoryManager | None:
        """The history manager, or None for the default file-backed store."""
        return self._history_manager

    @history_manager.setter
    def history_manager(self, value: AnyHistoryManager | None) -> None:
        """Set the history manager, or None for the default file-backed store."""
        if value is not None and not isinstance(value, AnyHistoryManager):
            raise TypeError(
                f"{self._surface_owner_name}.history_manager must be an AnyHistoryManager or "
                f"None, got {type(value).__name__}. Subclass "
                f"zrb.llm.capabilities.history_manager.any_history_manager.AnyHistoryManager."
            )
        self._history_manager = value

    @property
    def include_default_ui(self) -> bool:
        """Whether the default UI should be included."""
        return self._include_default_ui

    @include_default_ui.setter
    def include_default_ui(self, value: bool) -> None:
        """Set whether the default UI should be included."""
        self._include_default_ui = value

    @property
    def hook_manager(self) -> "HookManager | None":
        """The `HookManager` passed at construction, or None for "fresh per run"."""
        return self._hook_manager

    @hook_manager.setter
    def hook_manager(self, value: "HookManager | None") -> None:
        """Replace the hook manager, or None to go back to "fresh per run"."""
        if value is not None and not isinstance(value, HookManager):
            raise TypeError(
                f"{self._surface_owner_name}.hook_manager must be a HookManager or None, "
                f"got {type(value).__name__}."
            )
        self._hook_manager = value

    @property
    def active_hook_manager(self) -> "HookManager | None":
        """The `HookManager` created for the run currently in flight, if any."""
        return self._active_hook_manager

    @active_hook_manager.setter
    def active_hook_manager(self, value: "HookManager | None") -> None:
        """Record the `HookManager` a run just created, for teardown to reach."""
        self._active_hook_manager = value

    @property
    def before_session(self) -> Callable[[AnyContext], None] | None:
        """Called once at the start of a run, before the session and its hooks.

        The seam a host uses to apply what this run was told, where the
        environment and `zrb_init.py` otherwise decide: the speech and dictation
        presets resolve when the session starts, and the memory hooks decide at
        registration whether they join, so a setting written after either has
        already run changes nothing. The built-in chat task passes its launch
        flags through here.
        """
        return self._before_session

    @before_session.setter
    def before_session(self, value: Callable[[AnyContext], None] | None) -> None:
        """Replace the pre-session callable, or None to run nothing."""
        if value is not None and not callable(value):
            raise TypeError(
                f"{self._surface_owner_name}.before_session must be callable or None, "
                f"got {type(value).__name__}."
            )
        self._before_session = value

    @property
    def yolo(self) -> BoolAttr:
        """The raw `yolo` attribute (unevaluated bool/template/callable)."""
        return self._yolo

    @property
    def system_prompt(self):
        """The raw `system_prompt` attribute."""
        return self._system_prompt

    @property
    def active_skills(self) -> "StrListAttr | None":
        """Names of skills pre-activated for the session."""
        return self._active_skills

    @property
    def message(self) -> "StrAttr | None":
        """The raw initial-message attribute."""
        return self._message

    @property
    def attachment(self):
        """The raw initial-attachment attribute."""
        return self._attachment

    @property
    def interactive(self) -> BoolAttr:
        """The raw `interactive` attribute."""
        return self._interactive

    @property
    def enable_rewind(self) -> bool | None:
        """Whether the session can roll back to an earlier turn, or None for the config default."""
        return self._enable_rewind

    @property
    def snapshot_dir(self) -> "StrAttr | None":
        """The raw rewind-snapshot-directory attribute."""
        return self._snapshot_dir

    @property
    def capabilities(self) -> "list[AbstractCapability[None]]":
        """pydantic-ai capabilities enabled for the run."""
        return self._capabilities

    @property
    def conversation_name(self) -> "StrAttr | None":
        """The raw `conversation_name` attribute."""
        return self._conversation_name

    @property
    def model(self):
        """The raw `model` attribute."""
        return self._model

    @property
    def model_settings(self):
        """The raw `model_settings` attribute."""
        return self._model_settings

    @property
    def ui_config(self) -> "UIConfig":
        """UI-backend settings, built on first read for a task that never chats."""
        if self._ui_config is None:
            self._ui_config = UIConfig()
        return self._ui_config

    @ui_config.setter
    def ui_config(self, value: "UIConfig") -> None:
        """Replace the UI config wholesale."""
        if not isinstance(value, UIConfig):
            raise TypeError(
                f"{self._surface_owner_name}.ui_config must be a UIConfig, "
                f"got {type(value).__name__}."
            )
        self._ui_config = value

    @property
    def markdown_theme(self) -> "Theme | None":
        """Rich theme used to render the assistant's markdown."""
        return self._markdown_theme

    @markdown_theme.setter
    def markdown_theme(self, value: "Theme | None") -> None:
        """Replace the markdown theme, or None for the default.

        Unguarded: an isinstance check would import `rich` on every `import zrb`.
        """
        self._markdown_theme = value

    def _init_chat_config(
        self,
        *,
        system_prompt: "Callable[[AnyContext], str | None] | str | None",
        prompt_manager: "PromptManager | None",
        active_skills: "StrListAttr | None",
        message: "StrAttr | None",
        attachment: "UserContent | list[UserContent] | Callable[[AnyContext], UserContent | list[UserContent]] | None",
        model: "Callable[[AnyContext], Model | str | None] | Model | str | None",
        model_settings: "ModelSettings | Callable[[AnyContext], ModelSettings] | None",
        capabilities: "list[AbstractCapability[None]] | None",
        llm_limiter: "LLMLimiter | None",
        hook_manager: "HookManager | None",
        yolo: BoolAttr,
        interactive: BoolAttr,
        ui_config: "UIConfig | None",
        markdown_theme: "Theme | None",
        include_default_ui: bool,
        enable_rewind: "bool | None",
        snapshot_dir: "StrAttr | None",
    ) -> None:
        self._system_prompt = system_prompt
        self._active_skills = active_skills
        self._prompt_manager = (
            create_default_prompt_manager(system_prompt, active_skills)
            if prompt_manager is None
            else prompt_manager
        )
        self._message = message
        self._attachment = attachment
        self._model = model
        self._model_settings = model_settings
        self._capabilities = capabilities or []
        self._llm_limiter = llm_limiter
        self._hook_manager = hook_manager
        # Set per execution in _create_llm_task_core; the interactive teardown
        # fires the terminal SESSION_END on it.
        self._active_hook_manager: HookManager | None = None
        # Set by a host that needs a run's own settings applied first; see the
        # `before_session` property.
        self._before_session: Callable[[AnyContext], None] | None = None
        self._yolo = yolo
        self._interactive = interactive
        self._ui_config = ui_config
        self._markdown_theme = markdown_theme
        self._include_default_ui = include_default_ui
        self._enable_rewind = enable_rewind
        self._snapshot_dir = snapshot_dir
