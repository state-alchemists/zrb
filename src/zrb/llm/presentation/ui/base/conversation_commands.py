"""Conversation slash-commands for `BaseUI`.

Exit, help, save/load, rewind (snapshot restore), redirect-output, copy,
and attach. Composed into `BaseUICommands` as `self._conversation`.

Each `handle_*` returns ``True`` if the input was consumed, ``False``
otherwise.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
from functools import partial
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.conversation_edits import (
    copy_conversation,
    truncate_conversation,
)
from zrb.llm.capabilities.history_manager.conversation_naming import (
    ConversationNamingError,
    should_auto_name,
    suggest_slug,
    with_slug,
)
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.llm.contracts.shared.goal_badge import refresh_goal_badge
from zrb.llm.contracts.shared.goal_store import goal_manager
from zrb.llm.contracts.util.attachment import get_media_type, get_oversized_by
from zrb.llm.contracts.util.subagent_session_naming import (
    parse_delegated_agent_id,
    parse_delegated_session,
)
from zrb.util.cli.style import stylize_error, stylize_muted, stylize_warning
from zrb.util.string.name import get_conversation_key, safe_segment

if TYPE_CHECKING:
    from zrb.llm.capabilities.snapshot.manager import SnapshotManager
    from zrb.llm.presentation.ui.base.ui import BaseUI

logger = logging.getLogger(__name__)


_AUTO_NAME_POLL_SECONDS = 0.2


class BaseUIConversationCommands:
    """Conversation-management slash commands for BaseUI."""

    def __init__(self, base_ui: "BaseUI") -> None:
        self._base_ui = base_ui
        # One naming task per conversation, so switching sessions mid-naming
        # drops nothing.
        self._auto_name_tasks: dict[str, asyncio.Task] = {}

    # exit / info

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

    # save / load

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
                    # The saved copy keeps the conversation's rewind history.
                    if self._base_ui.snapshot_manager is not None:
                        self._schedule_history_copy(
                            self._base_ui.snapshot_manager, previous_name, name
                        )
                    self._base_ui.conversation_session_name = name
                    self._carry_goal_to_saved_session(previous_name, name)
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

    # auto-naming (ADR-0097)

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
        as idle live sessions (ADR-0097); returns how many were added."""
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
            if not history:  # missing or unreadable: nothing to continue from
                continue
            found[agent_id] = (delegated[1], history, saved)
        # Registered only once every transcript has loaded, so a failed load
        # leaves no half-restored sessions behind.
        for agent_id, (agent_name, history, saved) in found.items():
            buffered = BufferedUI(ui, session_id=session_id)
            buffered.set_activity_id(agent_id)
            entry = live_subagent_session_registry.restore_session(
                session_id, agent_id, agent_name, sub_agent_manager, buffered, history
            )
            # Turns sent to a restored sub-agent are saved like the original's.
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
                    # The usage meter tracks spend per loaded conversation;
                    # past sessions' spend is not persisted, so start fresh.
                    self._base_ui.usage.reset()
                    self.apply_persona_for_session(name)
                    self.restore_subagent_sessions(name)
                except Exception as e:
                    # Roll back both the session-name switch (or later turns
                    # persist under the wrong conversation) and any partial
                    # persona swap.
                    self._base_ui.conversation_session_name = previous_name
                    self._apply_persona_state(persona_before)
                    # The goal belongs to the session, so the badge follows the
                    # name back — otherwise it describes a conversation this UI
                    # is no longer in.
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

    # persona-swap-on-/load
    #
    # Loading a delegated sub-agent's transcript (`subagent_session_naming.py`)
    # also swaps the persona, so new messages go to that sub-agent; loading an
    # ordinary session restores the main agent.

    def apply_persona_for_session(self, name: str) -> None:
        delegated = parse_delegated_session(name)
        if delegated is None:
            self._restore_main_persona()
            return
        self._swap_to_subagent_persona(delegated[1])

    # rewind

    def handle_rewind_command(self, text: str) -> bool:
        text = text.strip()
        for cmd in self._base_ui.rewind_commands:
            if not (
                text.lower() == cmd.lower()
                or text.lower().startswith(cmd.lower() + " ")
            ):
                continue
            # Availability is checked after the token match so unrelated
            # input still reaches the next handler.
            if not self._base_ui.snapshot_manager:
                self._base_ui.append_to_output(
                    stylize_warning(self._rewind_unavailable_message())
                )
                return True
            arg = text[len(cmd) :].strip()

            async def do_rewind(cmd=cmd, arg=arg):
                snapshot_manager = self._base_ui.snapshot_manager
                if snapshot_manager is None:
                    return
                if snapshot_manager.unavailable_reason:
                    self._base_ui.append_to_output(
                        stylize_warning(
                            "\n  ⏳ Rewind is off for this session: "
                            f"{snapshot_manager.unavailable_reason}.\n"
                        )
                    )
                    return
                # list_snapshots shells out to git; keep it off the UI thread.
                snapshots = await asyncio.to_thread(snapshot_manager.list_snapshots)
                if arg:
                    sha, message_count = self._resolve_snapshot_arg(snapshots, arg)
                    if sha is None and message_count is None:
                        return
                    await self._restore_snapshot(snapshot_manager, sha, message_count)
                else:
                    self._show_snapshot_list(cmd, snapshots)

            task = asyncio.create_task(do_rewind())
            self._base_ui.background_tasks.add(task)
            task.add_done_callback(self._base_ui.background_tasks.discard)
            return True
        return False

    # redirect / attach

    def last_ai_response(self) -> str:
        """Last AI response text: the live one, else the latest from history.

        ``last_output`` is only populated after a live turn this run. On a
        freshly loaded ``chat --session ...`` the transcript is replayed from
        disk, so fall back to the most recent assistant message in history.
        """
        content = self._base_ui.display.last_output
        if content:
            return content
        try:
            messages = self._base_ui.history_manager.load(
                self._base_ui.conversation_session_name
            )
        except Exception:
            return ""
        # lazy: tests patch extract_last_response_text; hoisting bypasses the mock
        from zrb.llm.contracts.util.history_formatter import extract_last_response_text

        return extract_last_response_text(messages)

    def write_text_to_file(self, path: str, content: str) -> None:
        """Expand/absolutize `path`, create parent dirs, and write `content`.

        Not `zrb.util.file.write_file`: that normalizes trailing newlines, and
        this must write exactly what the user is saving.
        """
        expanded_path = os.path.abspath(os.path.expanduser(path))
        os.makedirs(os.path.dirname(expanded_path), exist_ok=True)
        with open(expanded_path, "w", encoding="utf-8") as f:
            f.write(content)

    def copy_to_clipboard_and_report(self, content: str, success_message: str) -> None:
        """Copy `content` to the clipboard, appending a success/failure line."""
        # lazy: tests patch clipboard.copy_text; hoisting bypasses the mock
        from zrb.util.clipboard import copy_text

        if copy_text(content):
            self._base_ui.append_to_output(stylize_muted(success_message))
        else:
            self._base_ui.append_to_output(
                stylize_error("\n  ❌ Failed to copy to clipboard.\n")
            )

    def handle_redirect_command(self, text: str) -> bool:
        text = text.strip()
        for cmd in self._base_ui.redirect_output_commands:
            # Bare command → copy last output to clipboard.
            if text.lower() == cmd.lower():
                content = self.last_ai_response()
                if not content:
                    self._base_ui.append_to_output(
                        stylize_error("\n  ❌ No AI response available to copy.\n")
                    )
                    return True
                self.copy_to_clipboard_and_report(
                    content, "\n  📋 Last output copied to clipboard.\n"
                )
                return True

            # Command with arg → redirect to file.
            prefix = f"{cmd} "
            if text.lower().startswith(prefix):
                path = _redirect_target(text[len(prefix) :])
                if path is None:
                    continue  # prose, not a filename: the line stays text

                content = self.last_ai_response()
                if not content:
                    self._base_ui.append_to_output(
                        stylize_error("\n  ❌ No AI response available to redirect.\n")
                    )
                    return True

                try:
                    self.write_text_to_file(path, content)
                    self._base_ui.append_to_output(
                        stylize_muted(f"\n  📝 Last output redirected to: {path}\n")
                    )
                except Exception as e:
                    self._base_ui.append_to_output(
                        stylize_error(f"\n  ❌ Failed to redirect output: {e}\n")
                    )

                return True
        return False

    # copy

    def handle_copy_command(self, text: str) -> bool:
        text = text.strip()
        for cmd in self._base_ui.copy_commands:
            # Bare command → copy full transcript to clipboard.
            if text.lower() == cmd.lower():
                try:
                    transcript = self._load_transcript("copy")
                    if transcript is not None:
                        self.copy_to_clipboard_and_report(
                            transcript, "\n  📋 Full transcript copied to clipboard.\n"
                        )
                except Exception as e:
                    self._base_ui.append_to_output(
                        stylize_error(f"\n  ❌ Failed to copy transcript: {e}\n")
                    )
                return True

            # Command with arg → write transcript to file.
            prefix = f"{cmd} "
            if text.lower().startswith(prefix):
                path = text[len(prefix) :].strip()
                if not path:
                    continue
                try:
                    transcript = self._load_transcript("save")
                    if transcript is not None:
                        self.write_text_to_file(path, transcript)
                        self._base_ui.append_to_output(
                            stylize_muted(f"\n  📝 Transcript saved to: {path}\n")
                        )
                except Exception as e:
                    self._base_ui.append_to_output(
                        stylize_error(f"\n  ❌ Failed to save transcript: {e}\n")
                    )
                return True
        return False

    def handle_attach_command(self, text: str) -> bool:
        text = text.strip()
        for cmd in self._base_ui.attach_commands:
            prefix = f"{cmd} "
            if text.lower().startswith(prefix):
                path = text[len(prefix) :].strip()
                self.submit_attachment(path)
                return True
        return False

    def submit_attachment(self, path: str):
        self._base_ui.append_to_output(stylize_muted(f"\n  🔢 Attach {path}...\n"))
        expanded_path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(expanded_path):
            self._base_ui.append_to_output(
                stylize_error(f"\n  ❌ File not found: {path}\n")
            )
            return
        if not get_media_type(expanded_path):
            self._base_ui.append_to_output(
                stylize_error(f"\n  ❌ Unsupported file type: {path}\n")
            )
            return
        oversized_by = get_oversized_by(expanded_path)
        if oversized_by is not None:
            actual, limit = oversized_by
            self._base_ui.append_to_output(
                stylize_error(
                    f"\n  ❌ File too large: {path} "
                    f"({actual} bytes, limit {limit} bytes)\n"
                )
            )
            return
        if expanded_path in self._base_ui.pending_attachments:
            self._base_ui.append_to_output(
                stylize_error(f"\n  📎 Already attached: {path}\n")
            )
            return
        self._base_ui.pending_attachments.append(expanded_path)
        self._base_ui.append_to_output(stylize_muted(f"\n  📎 Attached: {path}\n"))

    def _schedule_history_copy(
        self, manager: "SnapshotManager", source: str, target: str
    ) -> None:
        """Give *target* the rewind history *source* has. Calling
        `copy_history` registers the copy at once, before the session
        switches to *target*, so no snapshot of *target* can land first; the
        task records it beside the store and applies it off the UI thread.
        Never fails the save it belongs to: the chat history is written
        either way."""
        copy = manager.copy_history(source, target)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No loop to run it on: still registered, so the next operation
            # applies it — unrecorded, so only while this session lasts.
            copy.close()
            return
        task = loop.create_task(copy)
        self._base_ui.background_tasks.add(task)
        task.add_done_callback(self._base_ui.background_tasks.discard)

    def _carry_goal_to_saved_session(self, source: str, target: str) -> None:
        """Give the saved copy the contract its conversation was working to,
        then point the badge at it. Never fails the save it belongs to: the
        conversation is on disk either way."""
        try:
            goal_manager.copy_goal(source, target)
        except OSError as e:
            logger.debug(f"Copying the goal from '{source}' to '{target}' failed: {e}")
        refresh_goal_badge(target, ui=self._base_ui)

    def _move_goal_to_new_name(self, old_name: str, new_name: str) -> None:
        """Carry the goal across a rename, and point the badge at the new name.

        The rename happens after the first turn, so a goal created during that
        turn would otherwise be left under a name nothing reads again — and the
        badge would describe a session that no longer exists.
        """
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
            # A turn still running would save under the old name, so wait for
            # it to end; a name chosen meanwhile stays.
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
        """Warn when a bare argument-command is typed without its argument.

        The dispatch table recognizes the bare token (`_is_command_match` matches an
        exact token even for prefix commands), so if no handler consumes it the
        literal text would be forwarded to the LLM as a chat message. Consuming
        it here turns that dead end into an actionable hint.
        """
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
        # Already resolved; the chat's factories would re-add the main tools.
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
        """Capture the main agent's config the first time it's swapped away
        from, so `_restore_main_persona` always restores the *original*
        persona rather than whichever sub-agent was active most recently."""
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
        """Snapshot every piece of state a persona swap mutates, for rollback."""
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

    def _rewind_unavailable_message(self) -> str:
        """Why rewind is unavailable, and the setting that enables it.

        `snapshot_manager` is None when `enable_rewind`, `snapshot_dir`, or
        the conversation-session name is missing. The first has its own env
        knob and gets its own message; the other two do not, so they share
        one that names the session requirement.
        """
        prefix = CFG.ENV_PREFIX
        if not CFG.LLM_REWIND_ENABLED:
            return (
                "\n  ⏳ Rewind is not enabled.\n"
                f"     Set {prefix}_LLM_REWIND_ENABLED=on and restart.\n"
            )
        return (
            "\n  ⏳ Rewind is unavailable in this session — it needs a named "
            f"conversation and a snapshot directory ({prefix}_LLM_SNAPSHOT_DIR).\n"
        )

    def _resolve_snapshot_arg(
        self, snapshots: list, arg: str
    ) -> tuple[str | None, int | None]:
        """Resolve `/rewind <index|sha>` to (sha, message_count).

        Returns (None, None) after rendering an error when the index is out
        of range; a SHA prefix that matches nothing falls through to a plain
        restore attempt, which reports its own failure.
        """
        try:
            idx = int(arg) - 1
            if 0 <= idx < len(snapshots):
                return snapshots[idx].sha, snapshots[idx].message_count
            self._base_ui.append_to_output(
                stylize_error(f"\n  ❌ No snapshot at index {arg}\n")
            )
            return None, None
        except ValueError:
            for snap in snapshots:
                if snap.sha.startswith(arg):
                    return snap.sha, snap.message_count
            return arg, None

    def _show_snapshot_list(self, cmd: str, snapshots: list) -> None:
        if not snapshots:
            self._base_ui.append_to_output(
                stylize_muted(
                    "\n  No snapshots yet. Snapshots are taken "
                    "before each AI turn.\n"
                )
            )
            return
        lines = ["\n  Snapshots (newest first):"]
        for i, snap in enumerate(snapshots, 1):
            lines.append(f"  {i:>3}. [{snap.sha[:8]}] {snap.timestamp}  {snap.label}")
        lines.append(f"\n  Use `{cmd} <number>` or `{cmd} <sha>` to restore.\n")
        self._base_ui.append_to_output(stylize_muted("\n".join(lines)))

    async def _restore_snapshot(
        self,
        snapshot_manager: "SnapshotManager",
        sha: str | None,
        message_count: int | None,
    ) -> None:
        if sha is None:
            return
        self._base_ui.is_thinking = True
        self._base_ui.display.invalidate_ui()
        try:
            self._base_ui.append_to_output(
                stylize_muted(f"\n  ⏪ Restoring snapshot {sha[:8]}...\n")
            )
            outcome = await snapshot_manager.restore_snapshot(sha)
            if outcome.restored:
                # The chat rewinds with the files, even when some were left
                # behind: every other file is back, and a second /rewind to
                # the same snapshot finishes them.
                if message_count is not None:
                    try:
                        truncate_conversation(
                            self._base_ui.history_manager,
                            self._base_ui.conversation_session_name,
                            message_count,
                        )
                    except Exception as e:
                        logger.warning(f"Failed to rewind conversation history: {e}")
                self._base_ui.append_to_output(
                    _describe_restore(sha, outcome.left_behind)
                )
            else:
                self._base_ui.append_to_output(
                    stylize_error("\n  ❌ Failed to restore snapshot.\n")
                )
        finally:
            self._base_ui.is_thinking = False
            self._base_ui.display.invalidate_ui()

    def _load_transcript(self, verb: str) -> str | None:
        """The full conversation transcript, or None after reporting that
        there is no history to `verb`."""
        messages = self._base_ui.history_manager.load(
            self._base_ui.conversation_session_name
        )
        if not messages:
            self._base_ui.append_to_output(
                stylize_error(f"\n  ❌ No conversation history to {verb}.\n")
            )
            return None
        # lazy: tests patch format_history_as_text; hoisting bypasses the mock
        from zrb.llm.contracts.util.history_formatter import format_history_as_text

        return format_history_as_text(messages, full=True)


def _redirect_target(argument: str) -> str | None:
    """The one path a redirect names, or None when the line is prose instead.

    A redirect's argument is a filename, and a filename is one word: a shell
    refuses `> a b` as an "ambiguous redirect", and prose pasted after the
    command arrives with spaces or a newline in it. Writing that as a file
    would leave a document named after the paragraph, so the line is treated as
    the text it is. Quoting or escaping a path with spaces still works, exactly
    as a shell wants it.
    """
    argument = argument.strip()
    if not argument:
        return None
    try:
        # Windows paths use backslashes, which POSIX shlex reads as escapes.
        tokens = shlex.split(argument, posix=os.name != "nt")
    except ValueError:
        return None  # unbalanced quote: prose, not a path
    if len(tokens) != 1:
        return None  # several words: a paragraph, not a filename
    return tokens[0].strip('"') if os.name == "nt" else tokens[0]


def _describe_restore(sha: str, left_behind: tuple[str, ...]) -> str:
    if not left_behind:
        return stylize_muted(f"\n  ✅ Snapshot {sha[:8]} restored.\n")
    listing = "".join(f"\n     - {path}" for path in left_behind)
    return stylize_warning(
        f"\n  ❗ Snapshot {sha[:8]} restored, except these files, which may "
        f"not have been written:{listing}\n"
        "     Close programs holding them or fix their permissions, then run the "
        "same /rewind again.\n"
    )
