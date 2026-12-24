"""`/exec`, `/btw` and custom-command handlers for `BaseUI`.

Each `handle_*` returns ``True`` if the input was consumed.
"""

from __future__ import annotations

import asyncio
import codecs
import time
from datetime import datetime
from typing import TYPE_CHECKING

from zrb.cmd.command import terminate_process, wait_for_exit_and_drain
from zrb.llm.contracts.config.model_resolver import (
    apply_model_hooks,
    resolve_configured_model,
)
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.contracts.shared.request_log import (
    REASON_SIDE_QUESTION,
    record_standalone_requests,
)
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_OTHER,
    get_elapsed_ms,
    record_agent_usage,
)
from zrb.llm.orchestration.custom_command.resolver import (
    get_custom_command_match,
    run_custom_command,
)
from zrb.llm.presentation.ui.base.message_queue import QueuedMessage
from zrb.util.cli.style import stylize_error, stylize_muted
from zrb.util.exception import exception_summary

if TYPE_CHECKING:
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.base.ui import BaseUI


class BaseUIExecCommands:
    """Shell-exec / side-question / custom-command handlers for BaseUI."""

    def __init__(self, base_ui: "BaseUI") -> None:
        self._base_ui = base_ui

    # exec (shell)

    def handle_exec_command(self, text: str) -> bool:
        if self._base_ui.is_thinking:
            return False

        for cmd in self._base_ui.exec_commands:
            prefix = f"{cmd} "
            if text.strip().lower().startswith(prefix):
                shell_cmd = text.strip()[len(prefix) :].strip()
                if not shell_cmd:
                    return True

                self._enqueue_exec(shell_cmd)
                return True
        return False

    async def run_shell_command(self, cmd: str):
        ui = self._base_ui
        ui.is_thinking = True
        ui.display.invalidate_ui()
        timestamp = datetime.now().strftime("%H:%M")
        process = None

        try:
            ui.append_to_output(f"\n💻 {timestamp} >> {cmd}\n")
            ui.append_to_output(stylize_muted("\n  🔢 Executing...\n"))

            # Shell on purpose: cmd is what the user typed into /exec. Its own
            # session so whatever it backgrounds is stopped with it.
            process = await asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            return_code = await self._wait_for_shell(process)
            # `cmd &` is not left running: /exec ends with everything it started.
            await _stop_process(process)
            self._report_shell_exit(return_code)
        except asyncio.CancelledError:
            # Reap the child before touching the UI, so an output failure
            # during teardown cannot orphan the process.
            await _stop_process(process)
            ui.append_to_output("\n[Cancelled]\n")
            raise
        except Exception as e:
            await _stop_process(process)
            ui.append_to_output(f"\n[Error: {exception_summary(e)}]\n")
        finally:
            ui.is_thinking = False
            ui.running_llm_task = None
            await ui.update_system_info()
            ui.display.invalidate_ui()

    # /btw side question

    def handle_btw_command(self, text: str) -> bool:
        """Handle /btw <question>: a side question not saved to history.

        Runs as a background task, bypassing the message queue.
        """
        text = text.strip()
        for cmd in self._base_ui.btw_commands:
            prefix = f"{cmd} "
            if text.lower().startswith(prefix):
                question = text[len(prefix) :].strip()
                if not question:
                    continue

                async def job(q=question):
                    # Via `_base_ui` so a subclass/test override is honored.
                    await self._base_ui.stream_btw_response(self._base_ui.llm_task, q)

                task = asyncio.create_task(job())
                self._base_ui.background_tasks.add(task)
                task.add_done_callback(self._base_ui.background_tasks.discard)
                return True
        return False

    async def stream_btw_response(self, llm_task: "LLMTask", question: str):
        """Answer *question* with a fresh tool-less agent, unsaved to history.

        Where the exchange appears is the UI's call: the three `*_side_question`
        methods default to the transcript, and the terminal UI overrides them to
        fill its `/btw` panel instead — a side answer never scrolls the
        conversation the user is reading.
        """
        # Answers arrive in their own background task; the token is how a late
        # one tells the UI it no longer belongs to what is on screen.
        request = self._base_ui.begin_side_question(question)
        try:
            history = self._load_side_question_history()
            agent = self._create_side_question_agent(llm_task)
            started_at = time.monotonic()
            result = await agent.run(question, message_history=history)
            record_agent_usage(
                result,
                component=COMPONENT_OTHER,
                duration_ms=get_elapsed_ms(started_at),
            )
            record_standalone_requests(
                result,
                REASON_SIDE_QUESTION,
                component=COMPONENT_OTHER,
                history=history,
            )
            answer = result.output if hasattr(result, "output") else str(result)
            self._base_ui.end_side_question(answer, request)
        except asyncio.CancelledError:
            self._base_ui.cancel_side_question(request)
            raise
        except Exception as e:
            self._base_ui.fail_side_question(exception_summary(e), request)
        finally:
            self._base_ui.display.invalidate_ui()

    # custom commands

    def handle_custom_command(self, text: str) -> bool:
        text = text.strip()
        if not text:
            return False
        if self._base_ui.is_thinking:
            match = get_custom_command_match(text, self._base_ui.custom_commands)
            if match is None or not match[0].can_run_while_thinking:
                return False

        outcome = run_custom_command(text, self._base_ui.custom_commands, self._base_ui)
        if outcome is None:
            return False
        if outcome.prompt is not None:
            self._base_ui.submit_message(outcome.prompt)
        elif outcome.reply:
            self._base_ui.append_to_output(stylize_muted(f"\n  {outcome.reply}\n"))
        return True

    def _enqueue_exec(self, shell_cmd: str) -> None:
        """Queue one `/exec` job, run when the turn queue reaches it.

        Outside the dispatch loop on purpose: the job's closure reads
        `entry.text` when it runs, so an edit made while it waits applies, and
        keeping it out of the loop leaves no loop variable for that closure to
        follow to a later match.
        """
        entry = QueuedMessage(
            text=shell_cmd,
            attachments=[],
            kind="exec",
            run=lambda: self.run_shell_command(entry.text),
        )
        self._base_ui.effective_message_queue.put_nowait(entry)

    async def _wait_for_shell(self, process: "asyncio.subprocess.Process") -> int:
        """Stream the process's output to the UI; return its exit code."""
        readers = asyncio.gather(
            self._stream_output(process.stdout),
            self._stream_output(process.stderr),
        )
        return await wait_for_exit_and_drain(
            process, readers, reporter=self._base_ui.append_to_output
        )

    async def _stream_output(self, stream: "asyncio.StreamReader | None") -> None:
        # Read bounded chunks, not lines: readline() clears its buffer when a
        # line overruns the reader limit, losing the prefix of a command that
        # writes megabytes without a newline.
        if stream is None:
            return
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while True:
            chunk = await stream.read(65536)
            text = decoder.decode(chunk, final=not chunk)
            if text:
                self._base_ui.append_to_output(text, end="")
            if not chunk:
                return

    def _report_shell_exit(self, return_code: int) -> None:
        if return_code == 0:
            self._base_ui.append_to_output(
                stylize_muted("\n  ✅ Command finished successfully.\n")
            )
        else:
            self._base_ui.append_to_output(
                stylize_error(f"\n  ❌ Command failed with exit code {return_code}.\n")
            )

    def _load_side_question_history(self) -> list:
        """The conversation so far, minus system prompts.

        A `SystemPromptPart` would conflict with the side-question agent's own.
        """
        # lazy: heavy transitive (pydantic_ai) via zrb.llm.contracts.types
        from zrb.llm.contracts.types import ModelRequest, SystemPromptPart

        raw_history = self._base_ui.history_manager.load(
            self._base_ui.conversation_session_name
        )
        history = []
        for msg in raw_history:
            if not isinstance(msg, ModelRequest):
                history.append(msg)
                continue
            clean_parts = [p for p in msg.parts if not isinstance(p, SystemPromptPart)]
            if clean_parts:
                history.append(ModelRequest(parts=clean_parts))
        return history

    def _create_side_question_agent(self, llm_task: "LLMTask"):
        # lazy: heavy transitive (pydantic_ai) via zrb.llm.engine.agent
        from zrb.llm.engine.agent import create_agent

        # `/model` stores the typed name, so resolve it against the
        # configured credentials (falling back to CFG's model).
        model = resolve_configured_model(self._base_ui.model or None)
        final_model = apply_model_hooks(
            model, llm_task.model_getter, llm_task.model_renderer
        )
        return create_agent(
            model=final_model,
            # The main prompt instructs tool use; this agent has no tools.
            system_prompt=get_prompt("side_question"),
            # No tools on this path; yolo=True keeps the output type
            # plain `str` instead of widening to `str | DeferredToolRequests`.
            yolo=True,
            resolve_model=False,
        )


async def _stop_process(process: "asyncio.subprocess.Process | None") -> None:
    """Terminate *process* and anything left in its session, then reap it."""
    if process is not None:
        await terminate_process(process, grace_seconds=1.0)
