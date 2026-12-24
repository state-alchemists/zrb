"""What `enable_speech` attaches to a task: the structured-reply switch, the
hook, stream and trigger registrations, and the slash commands."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.contracts.shared.feature_config import FeatureSessions
from zrb.llm.orchestration.custom_command.action_command import ActionCommand
from zrb.llm.presentation.speech.config import SpeechConfig

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand

CommandAction = Callable[[dict[str, str], Any], str]


def create_structured_reply_getter(
    sessions: FeatureSessions[Any],
) -> Callable[[], bool]:
    """Whether the agent should answer in the three-field shape.

    Read when the agent is built, not when speech is enabled: the built-in chat
    registers speech during import, and the session may be switched on or off
    later. A delegated task has no getter, so its answer stays text.
    """

    def is_structured_speech_reply_enabled() -> bool:
        session = sessions.get()
        return bool(
            CFG.HOOKS_ENABLED and session.speaker.is_enabled and session.has_reply_event
        )

    return is_structured_speech_reply_enabled


def create_registrations(
    task: Any, sessions: FeatureSessions[Any]
) -> list[tuple[str, Any]]:
    """The `(append_*, callback)` pairs *task* supports, each reaching the
    session current at call time."""

    def register_hooks(manager: "HookManager") -> None:
        sessions.get().register_hooks(manager)

    def create_commands() -> "list[AnyCustomCommand]":
        return sessions.get().create_commands()

    def observe_stream(event: Any) -> None:
        sessions.get().handle_stream_event(event)

    async def warm_up() -> AsyncIterator[None]:
        # Run as a trigger: triggers start after the UI captures output, and
        # loading a voice prints.
        sessions.get().warm_up()
        return
        yield

    registrations: list[tuple[str, Any]] = [
        ("append_hook_factory", register_hooks),
        ("append_stream_observer", observe_stream),
    ]
    # Only `LLMChatTask` takes custom commands and triggers; `LLMTask` has none.
    if callable(getattr(task, "append_custom_command", None)):
        registrations.append(("append_custom_command", create_commands))
    if callable(getattr(task, "append_trigger", None)):
        registrations.append(("append_trigger", warm_up))
    return registrations


def create_speech_commands(
    config: SpeechConfig, toggle: CommandAction, change_volume: CommandAction
) -> "list[AnyCustomCommand]":
    """The commands that switch speech on or off and change its volume."""
    commands: "list[AnyCustomCommand]" = [
        ActionCommand(
            command,
            toggle,
            description="Switch speech on or off",
            can_run_while_thinking=True,
        )
        for command in config.commands or []
    ]
    commands.extend(
        ActionCommand(
            command,
            change_volume,
            args=["level"],
            description=(
                "Change the voice's volume: `15` sets it to fifteen percent, "
                "+++ raises three steps, -- lowers two, and no argument "
                "reports the level"
            ),
            can_run_while_thinking=True,
        )
        for command in CFG.LLM_UI_COMMAND_VOLUME
    )
    return commands
