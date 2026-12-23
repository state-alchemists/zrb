"""Conversation slash-commands for `BaseUI`.

Exit, help, save/load, rewind (snapshot restore), redirect-output, copy,
and attach. Composed into `BaseUICommands` as `self._conversation`.

Each `handle_*` returns ``True`` if the input was consumed, ``False``
otherwise.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.conversation_edits import copy_conversation
from zrb.llm.capabilities.history_manager.conversation_naming import (
    ConversationNamingError,
    should_auto_name,
    suggest_slug,
    with_slug,
)
from zrb.llm.capabilities.session_message.store import forward_conversation
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.llm.contracts.shared.goal_badge import refresh_goal_badge
from zrb.llm.contracts.shared.goal_store import goal_manager
from zrb.llm.contracts.util.subagent_session_naming import (
    parse_delegated_agent_id,
    parse_delegated_session,
)
from zrb.llm.presentation.ui.base.export_commands import BaseUIExportCommands
from zrb.llm.presentation.ui.base.rewind_commands import BaseUIRewindCommands
from zrb.util.cli.style import stylize_error, stylize_muted, stylize_warning
from zrb.util.string.name import get_conversation_key, get_random_name, safe_segment

# How many names `/clear` draws before settling for the last.
_NAME_DRAWS = 10

if TYPE_CHECKING:
    from zrb.llm.capabilities.snapshot.manager import SnapshotManager
    from zrb.llm.presentation.ui.base.ui import BaseUI

logger = logging.getLogger(__name__)

_AUTO_NAME_POLL_SECONDS = 0.2


class BaseUIConversationCommands:
    """Conversation-management slash commands for BaseUI."""

    def __init__(self, base_ui: "BaseUI") -> None:
        self._base_ui = base_ui
        self._auto_name_tasks: dict[str, asyncio.Task] = {}
        self._rewind = BaseUIRewindCommands(base_ui)
        self._export = BaseUIExportCommands(base_ui)

    def handle_exit_command(self, text: str) -> bool:
        if text.strip().lower() in self._base_ui.exit_commands:
            self._base_ui.on_exit()
            return True
        return False

    def handle_info_command(self, text: str) -> bool:
        if text.strip().lower() in self._base_ui.info_commands:
            # Rendered by print_help, not wrapped in a style here: the panel
            # emits its own ANSI, which an enclosing style code would break.
            self._base_ui.print_help()
            return True
        return False

    def handle_save_command(self, text: str) -> bool:
        text = text.strip()
        if self._has_missing_argument_warning(
            text, self._base_ui.save_commands, "Conversation name required"
        ):
            return True
        for cmd in self._base_ui.save_commands:
            prefix = f"{cmd} "
            if text.lower().startswith(prefix):
                name = text[len(prefix) :].strip()
                if not name:
                    continue
                try:
                    previous_name = self._base_ui.conversation_session_name
                    copy_conversation(
                        self._base_ui.history_manager, previous_name, name
                    )
                    if self._base_ui.snapshot_manager is not None:
                        self._schedule_history_copy(
                            self._base_ui.snapshot_manager, previous_name, name
                        )
                    self._base_ui.conversation_session_name = name
                    self._carry_goal_to_saved_session(previous_name, name)
                    self._forward_session_messages(previous_name, name)
                    self._base_ui.append_to_output(
                        stylize_muted(
                            f"\n  💾 Conversation saved and switched to: {name}\n"
                        )
                    )
                except Exception as e:
                    self._base_ui.append_to_output(
                        stylize_error(f"\n  ❌ Failed to save conversation: {e}\n")
                    )
                return True
        return False

    def schedule_auto_name(self, user_message: str) -> None:
        """After a turn, rename a conversation that still has its generated
        name from *user_message*, in the background. Silent on any failure."""
        ui = self._base_ui
        name = ui.conversation_session_name
        if (
            name in self._auto_name_tasks
            or not hasattr(ui.history_manager, "rename")
            or not should_auto_name(name)
        ):
            return
        task = asyncio.get_running_loop().create_task(
            self._auto_name(name, user_message)
        )
        self._auto_name_tasks[name] = task
        ui.background_tasks.add(task)
        task.add_done_callback(ui.background_tasks.discard)

    def restore_subagent_sessions(self, name: str) -> int:
        """Re-register the sub-agent transcripts saved under conversation *name*
        as idle live sessions (ADR-0045); returns how many were added."""
        if parse_delegated_session(name) is not None:
            return 0
        # lazy: heavy transitive (pydantic_ai) via SubAgentManager.
        from zrb.llm.capabilities.tool.delegate import persist_subagent_history
        from zrb.llm.orchestration.subagent.live_session import (
            live_subagent_session_registry,
        )
        from zrb.llm.orchestration.subagent.manager.manager import sub_agent_manager
        from zrb.llm.presentation.ui.buffered.ui import BufferedUI

        ui = self._base_ui
        session_id = get_session_ownership_key(name)
        saved_names = ui.history_manager.search("")
        found: dict[str, tuple[str, list, str]] = {}
        for saved in saved_names:
            delegated = parse_delegated_session(saved)
            agent_id = parse_delegated_agent_id(saved)
            if (
                delegated is None
                or delegated[0] != safe_segment(get_conversation_key(name))
                or agent_id is None
                or agent_id in found
                or live_subagent_session_registry.get(session_id, agent_id)
                or sub_agent_manager.get_agent_definition(delegated[1]) is None
            ):
                continue
            history = ui.history_manager.load(saved)
            if not history:
                continue
            found[agent_id] = (delegated[1], history, saved)
        for agent_id, (agent_name, history, saved) in found.items():
            buffered = BufferedUI(ui, session_id=session_id)
            buffered.set_activity_id(agent_id)
            entry = live_subagent_session_registry.restore_session(
                session_id, agent_id, agent_name, sub_agent_manager, buffered, history
            )
            entry.persist_history = partial(persist_subagent_history, saved)
        return len(found)

    def handle_load_command(self, text: str) -> bool:
        text = text.strip()
        if self._has_missing_argument_warning(
            text, self._base_ui.load_commands, "Conversation name required"
        ):
            return True
        for cmd in self._base_ui.load_commands:
            prefix = f"{cmd} "
            if text.lower().startswith(prefix):
                name = text[len(prefix) :].strip()
                if not name:
                    continue
                previous_name = self._base_ui.conversation_session_name
                persona_before = self._capture_persona_state()
                self._base_ui.conversation_session_name = name
                try:
                    history = self._base_ui.history_manager.load(name)
                    self._base_ui.display.replay_history(history)
                    self._base_ui.usage.reset()
                    self.apply_persona_for_session(name)
                    self.restore_subagent_sessions(name)
                except Exception as e:
                    self._base_ui.conversation_session_name = previous_name
                    self._apply_persona_state(persona_before)
                    refresh_goal_badge(previous_name, ui=self._base_ui)
                    self._base_ui.append_to_output(
                        stylize_error(f"\n  ❌ Failed to load history: {e}\n")
                    )
                    return True
                refresh_goal_badge(name, ui=self._base_ui)
                self._base_ui.append_to_output(
                    stylize_muted(f"\n  📂 Conversation session switched to: {name}\n")
                )
                return True
        return False

    def is_clear_handled(self, text: str) -> bool:
        """Start a new, empty session without leaving the chat.

        The session being left is already on disk under its own name — every
        turn persists it — so nothing is saved or discarded here; the notice
        names it, so the way back is one `/load` away. Unlike `/load`, the
        screen is emptied too: a fresh session that sits under the old
        conversation reads as the same one.
        """
        ui = self._base_ui
        if text.strip().lower() not in [cmd.lower() for cmd in ui.clear_commands]:
            return False
        previous = ui.conversation_session_name
        name = self._unused_session_name()
        ui.conversation_session_name = name
        dropped = self._drop_queued_messages()
        # Before the reset: leaving a sub-agent persona writes a line of its own.
        self.apply_persona_for_session(name)
        ui.pending_attachments.clear()
        ui.reset_transcript()
        ui.usage.reset()
        refresh_goal_badge(name, ui=ui)
        way_back = ""
        if ui.load_commands and self._has_history(previous):
            way_back = (
                f" — `{ui.load_commands[0]} {previous}` returns to the previous one"
            )
        left_behind = f" ({dropped} queued message(s) dropped)" if dropped else ""
        ui.append_to_output(
            stylize_muted(f"\n  ✨ New session: {name}{way_back}{left_behind}\n")
        )
        return True

    def _unused_session_name(self) -> str:
        """A random name no saved conversation already holds.

        A name that is taken would save the next turn over that conversation.
        The generator draws from a small space, so a long-lived history store
        does collide; a few draws make a repeat vanishingly unlikely, and the
        last is used as is rather than looping on a store that always answers.
        """
        name = get_random_name()
        for _ in range(_NAME_DRAWS - 1):
            if not self._has_history(name):
                break
            name = get_random_name()
        return name

    def _drop_queued_messages(self) -> int:
        """Remove every message still waiting to start, and say how many.

        They were typed for the session being left; run after `/clear` they
        would land in the new one. The queue is the effective one, so a
        `MultiUI`'s shared queue is emptied rather than only this child's.
        """
        queue = self._base_ui.effective_message_queue
        waiting = queue.pending()
        for entry in waiting:
            queue.remove(entry)
        return len(waiting)

    def _has_history(self, name: str) -> bool:
        """Whether session *name* has anything saved to go back to."""
        try:
            return bool(self._base_ui.history_manager.load(name))
        except (OSError, ValueError):
            return False

    def apply_persona_for_session(self, name: str) -> None:
        """Swap persona to the delegated sub-agent if *name* is a sub-agent transcript."""
        delegated = parse_delegated_session(name)
        if delegated is None:
            self._restore_main_persona()
            return
        self._swap_to_subagent_persona(delegated[1])

    def handle_rewind_command(self, text: str) -> bool:
        return self._rewind.is_rewind_handled(text)

    def last_ai_response(self) -> str:
        return self._export.last_ai_response()

    def write_text_to_file(self, path: str, content: str) -> None:
        self._export.write_text_to_file(path, content)

    def copy_to_clipboard_and_report(self, content: str, success_message: str) -> None:
        self._export.copy_to_clipboard_and_report(content, success_message)

    def handle_redirect_command(self, text: str) -> bool:
        return self._export.is_redirect_handled(text)

    def handle_copy_command(self, text: str) -> bool:
        return self._export.is_copy_handled(text)

    def handle_attach_command(self, text: str) -> bool:
        return self._export.is_attach_handled(text)

    def submit_attachment(self, path: str) -> None:
        self._export.submit_attachment(path)

    def _schedule_history_copy(
        self, manager: "SnapshotManager", source: str, target: str
    ) -> None:
        copy = manager.copy_history(source, target)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            copy.close()
            return
        task = loop.create_task(copy)
        self._base_ui.background_tasks.add(task)
        task.add_done_callback(self._base_ui.background_tasks.discard)

    def _carry_goal_to_saved_session(self, source: str, target: str) -> None:
        try:
            goal_manager.copy_goal(source, target)
        except OSError as e:
            logger.debug(f"Copying the goal from '{source}' to '{target}' failed: {e}")
        refresh_goal_badge(target, ui=self._base_ui)

    def _forward_session_messages(self, source: str, target: str) -> None:
        """Send other sessions' messages for *source* to *target* (ADR-0091).

        `/save` moves the chat to *target*, so a peer still writing to the old
        name would reach an inbox nobody reads. The saved history is untouched:
        this only redirects session-message traffic, and a failure costs that,
        never the save."""
        if not CFG.LLM_SESSION_MESSAGE_ENABLED:
            return
        try:
            forward_conversation(source, target)
        except OSError as e:
            logger.debug(
                f"Forwarding session messages from '{source}' to '{target}' "
                f"failed: {e}"
            )

    def _move_goal_to_new_name(self, old_name: str, new_name: str) -> None:
        try:
            goal_manager.rename_session(old_name, new_name)
        except OSError as e:
            logger.debug(
                f"Moving the goal from '{old_name}' to '{new_name}' failed: {e}"
            )
        refresh_goal_badge(new_name, ui=self._base_ui)

    async def _auto_name(self, old_name: str, user_message: str) -> None:
        ui = self._base_ui
        try:
            slug = await suggest_slug(user_message)
            while ui.is_thinking:
                await asyncio.sleep(_AUTO_NAME_POLL_SECONDS)
            if ui.conversation_session_name != old_name:
                return
            new_name = with_slug(old_name, slug)
            ui.history_manager.rename(old_name, new_name)  # type: ignore[attr-defined]
            if ui.snapshot_manager is not None:
                self._schedule_history_copy(ui.snapshot_manager, old_name, new_name)
            ui.conversation_session_name = new_name
            self._move_goal_to_new_name(old_name, new_name)
            ui.append_to_output(
                stylize_muted(f"\n  🔖 Conversation named: {new_name}\n")
            )
        except (ConversationNamingError, OSError) as e:
            CFG.LOGGER.debug(f"Auto-naming '{old_name}' failed: {e}")
        finally:
            self._auto_name_tasks.pop(old_name, None)

    def _has_missing_argument_warning(
        self,
        text: str,
        commands: list[str],
        message: str,
        arg_hint: str = "<name>",
    ) -> bool:
        for cmd in commands:
            if text.lower() == cmd.lower():
                self._base_ui.append_to_output(
                    stylize_warning(f"\n  ❗ {message} — usage: {cmd} {arg_hint}\n")
                )
                return True
        return False

    def _swap_to_subagent_persona(self, agent_name: str) -> None:
        # lazy: heavy transitive (pydantic_ai) via SubAgentManager.
        from zrb.llm.capabilities.prompt.manager import PromptManager
        from zrb.llm.orchestration.subagent.manager.manager import sub_agent_manager

        definition = sub_agent_manager.get_agent_definition(agent_name)
        if definition is None or definition.agent_instance or definition.agent_factory:
            self._base_ui.append_to_output(
                stylize_error(
                    f"\n  ❗ Cannot resume as sub-agent '{agent_name}': its "
                    "definition no longer exists, or it was built from a "
                    "pre-built agent instance that cannot be resumed this "
                    "way. Continuing as the main agent.\n"
                )
            )
            return
        resolved = sub_agent_manager.resolve_agent_build(
            definition, ctx=None, yolo=None
        )

        self._snapshot_main_persona_once()
        self._base_ui.llm_task.tools = resolved.tools
        self._base_ui.llm_task.tool_factories = []
        self._base_ui.llm_task.toolsets = resolved.toolsets
        self._base_ui.llm_task.prompt_manager = PromptManager(
            prompts=[resolved.system_prompt] if resolved.system_prompt else [],
            include_sections=[],
        )
        self._base_ui.model = resolved.model
        self._base_ui.persona.active_subagent = agent_name
        self._base_ui.append_to_output(
            stylize_muted(f"\n  🤖 Now driving as sub-agent: {agent_name}\n")
        )
        self._base_ui.display.invalidate_ui()

    def _restore_main_persona(self) -> None:
        snapshot = self._base_ui.persona.original_snapshot
        if snapshot is None:
            return
        self._base_ui.llm_task.tools = snapshot["tools"]
        self._base_ui.llm_task.tool_factories = snapshot["tool_factories"]
        self._base_ui.llm_task.toolsets = snapshot["toolsets"]
        self._base_ui.llm_task.prompt_manager = snapshot["prompt_manager"]
        self._base_ui.model = snapshot["model"]
        self._base_ui.persona.active_subagent = None
        self._base_ui.persona.original_snapshot = None
        self._base_ui.append_to_output(
            stylize_muted("\n  🤖 Back to the main agent.\n")
        )
        self._base_ui.display.invalidate_ui()

    def _snapshot_main_persona_once(self) -> None:
        if self._base_ui.persona.original_snapshot is not None:
            return
        self._base_ui.persona.original_snapshot = {
            "tools": list(self._base_ui.llm_task.tools),
            "tool_factories": list(self._base_ui.llm_task.tool_factories),
            "toolsets": list(self._base_ui.llm_task.toolsets),
            "prompt_manager": self._base_ui.llm_task.prompt_manager,
            "model": self._base_ui.model,
        }

    def _capture_persona_state(self) -> dict[str, Any]:
        return {
            "tools": self._base_ui.llm_task.tools,
            "tool_factories": self._base_ui.llm_task.tool_factories,
            "toolsets": self._base_ui.llm_task.toolsets,
            "prompt_manager": self._base_ui.llm_task.prompt_manager,
            "model": self._base_ui.model,
            "active_subagent_persona": self._base_ui.persona.active_subagent,
            "original_persona_snapshot": self._base_ui.persona.original_snapshot,
        }

    def _apply_persona_state(self, state: dict[str, Any]) -> None:
        self._base_ui.llm_task.tools = state["tools"]
        self._base_ui.llm_task.tool_factories = state["tool_factories"]
        self._base_ui.llm_task.toolsets = state["toolsets"]
        self._base_ui.llm_task.prompt_manager = state["prompt_manager"]
        self._base_ui.model = state["model"]
        self._base_ui.persona.active_subagent = state["active_subagent_persona"]
        self._base_ui.persona.original_snapshot = state["original_persona_snapshot"]
