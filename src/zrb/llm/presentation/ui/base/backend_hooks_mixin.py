"""The members a `BaseUI` backend overrides to draw and read.

`append_to_output`, `ask_user` and `run_async` are required; the rest have a
default that works for a plain scrolling transcript. A backend with more room
(the prompt-toolkit `UI`) overrides the side-question and panel hooks to draw
somewhere other than the transcript.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, TextIO

from zrb.llm.contracts.util.spoken import shown_text
from zrb.util.cli.style import stylize_muted

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui.display import AnyUIDisplay


class UIBackendHooksMixin:
    """Defaults for the members a backend replaces; `BaseUI` inherits them.

    Holds no state. Besides its own members it reads one thing, the `display`
    accessor every `AnyUI` provides, so any `AnyUI` can mix it in.
    """

    if TYPE_CHECKING:

        @property
        def display(self) -> AnyUIDisplay: ...

    def append_to_output(
        self,
        *values: object,
        sep: str = " ",
        end: str = "\n",
        file: TextIO | None = None,
        flush: bool = False,
        kind: str = "text",
    ):
        """[REQUIRED] Render output to the user.

        Args:
            *values: Objects to display (converted to string via str())
            sep: Separator between values (default: space)
            end: String appended after all values (default: newline)
            file: Ignored (for print() compatibility)
            flush: Ignored (for print() compatibility)
            kind: Output kind — "text", "progress", "tool_call", "usage", or
                  "thinking". Use this to apply visual distinction (e.g. faint
                  styling for non-"text" kinds in terminal, CSS classes in web).

        Example:
            def append_to_output(self, *values, sep=" ", end="\\n", kind="text", **kwargs):
                text = sep.join(str(v) for v in values) + end
                if kind != "text":
                    text = stylize_muted(text)
                print(text, end="")
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} must implement append_to_output()"
        )

    async def ask_user(
        self,
        prompt: str,
        output_to_parent: str = "",
        agent_id: str | None = None,
    ) -> str:
        """[REQUIRED] Show *prompt* (if any) and block until the user answers.

        Args:
            prompt: Prompt to display; may be empty.
            output_to_parent: Written to the parent UI's output before the
                   prompt (BufferedUI relays sub-agent approvals this way).
            agent_id: The originating sub-agent's id, so the answer routes
                   back to that agent's view.

        Returns:
            The user's input as a string.

        Example:
            async def ask_user(self, prompt, output_to_parent="", agent_id=None) -> str:
                if prompt:
                    print(prompt, end="", flush=True)
                return await asyncio.to_thread(input)
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} must implement ask_user()"
        )

    async def run_interactive_command(
        self, cmd: str | list[str], shell: bool = False
    ) -> Any:
        """Execute an interactive shell command, handing it the real terminal.

        Used by the diff and argument editors on an "edit" answer. The default
        raises `NotImplementedError`.

        Args:
            cmd: Command to execute (string or list of arguments)
            shell: If True, run through shell (supports pipes, etc.)

        Returns:
            Command result (implementation-dependent)

        Example:
            async def run_interactive_command(self, cmd, shell=False):
                proc = await asyncio.create_subprocess_shell(cmd, shell=shell)
                await proc.wait()
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} must implement run_interactive_command()"
        )

    async def run_async(self) -> str:
        """[REQUIRED] Run the UI event loop.

        It should:
        1. Start the message processing loop (via process_messages_loop)
        2. Submit initial message if provided (_initial_message)
        3. Start any trigger loops if configured
        4. Run until the UI is closed or cancelled
        5. Return the last output

        Returns:
            The last output from the conversation (or empty string).

        Example:
            async def run_async(self):
                self._process_messages_task = asyncio.create_task(
                    self.process_messages_loop()
                )
                if self._initial_message:
                    self.submit_user_message(self.llm_task, self._initial_message)
                try:
                    while self._running:
                        await asyncio.sleep(0.1)
                except asyncio.CancelledError:
                    pass
                finally:
                    self._process_messages_task.cancel()
                return self.display.last_output
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} must implement run_async()"
        )

    def stream_to_parent(
        self,
        *values: object,
        sep: str = " ",
        end: str = "\n",
        file: TextIO | None = None,
        flush: bool = False,
        kind: str = "text",
    ):
        """[OPTIONAL] Stream output immediately to the parent UI.

        Defaults to `append_to_output`; child UIs forward instead of buffering.

        Args:
            *values: Objects to stream
            sep: Separator between values
            end: String appended after all values
            file: Ignored
            flush: Ignored
            kind: Output kind — "text", "progress", "tool_call", "usage", or "thinking".
        """
        self.append_to_output(
            *values, sep=sep, end=end, file=file, flush=flush, kind=kind
        )

    def on_exit(self):
        """[OPTIONAL] Clean up when the user exits. Default: no-op."""
        pass

    def record_submitted_message(self, text: str) -> None:
        """Record a submitted user message for cross-session recall. No-op here."""

    @property
    def output_field_width(self) -> int | None:
        """Output width, or None; subclasses override `_get_output_field_width`."""
        return self._get_output_field_width()

    def begin_side_question(self, question: str) -> object:
        """[OPTIONAL] Show a side question while its answer is on the way.

        Default: echo it into the transcript, flagged as not saved to history.
        A UI with room for a panel of its own overrides this and the three
        methods below to fill that panel instead, so a `/btw` answer never
        scrolls the conversation the user is reading.

        Returns a token identifying this question. `end_side_question`,
        `fail_side_question` and `cancel_side_question` take it back so a UI
        showing one question at a time can drop an answer whose question it
        has moved past. The default does not care: each answer is appended
        where it arrives, in order.
        """
        timestamp = datetime.now().strftime("%H:%M")
        self.append_to_output(f"\n💭 {timestamp} >> {question.strip()}\n")
        self.append_to_output(
            stylize_muted("  (side question — not saved to history)\n")
        )
        return object()

    def end_side_question(self, answer: str, request: object | None = None) -> None:
        """[OPTIONAL] Show the answer. Default: render it into the transcript."""
        timestamp = datetime.now().strftime("%H:%M")
        self.append_to_output(f"\n🤖 {timestamp} >>\n")
        self.append_to_output("\n")
        # A side answer is a screen: history is not involved, and the markers
        # belong to the ear alone. It is run prose, so it takes the column the
        # run's lines stream at.
        self.display.append_answer(shown_text(answer))

    def fail_side_question(self, message: str, request: object | None = None) -> None:
        """[OPTIONAL] Report a side question that could not be answered."""
        self.append_to_output(f"\n[Error: {message}]\n")

    def cancel_side_question(self, request: object | None = None) -> None:
        """[OPTIONAL] Note that a side question was cancelled."""
        self.append_to_output("\n[Cancelled]\n")

    def show_panel(self, title: str, body: str) -> None:
        """[OPTIONAL] Show a command's reply in a panel instead of the transcript.

        Default: print it under its title, which is the same content in the
        same place an ordinary reply goes. The default `UI` overrides this to
        fill the panel docked above the input, so a table a user is reading
        does not scroll away with the next turn — as with `/btw`.
        """
        self.append_to_output(stylize_muted(f"\n  {title}\n{body}\n"))

    def _get_output_field_width(self) -> int | None:
        """[OPTIONAL] Width in characters for wrapping, or None for none."""
        return None
