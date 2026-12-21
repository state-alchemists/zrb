🔖 [Documentation Home](../README.md) > [LLM](./) > Custom UI

# LLM Custom UI and Approval Channels

Zrb's LLM tasks accept custom UIs and approval channels, so the agent can run over Telegram, Slack, Discord, a web app, or any other non-terminal interface.

---

## Table of Contents

- [Choosing a Level](#choosing-a-level)
- [Quick Start](#quick-start)
- [Level 1: SimpleUI (Request-Response)](#level-1-simpleui-request-response)
- [Level 2: EventDrivenUI (Callbacks)](#level-2-eventdrivenui-callbacks)
- [Level 3: BaseUI (Full Control)](#level-3-baseui-full-control)
- [BufferedOutputMixin (Rate-Limited Backends)](#bufferedoutputmixin-rate-limited-backends)
- [UIConfig](#uiconfig)
- [create_ui_factory()](#create_ui_factory)
- [Multiple Channels (CLI + External)](#multiple-channels-cli--external)
- [Approval Channels](#approval-channels)
- [Input Provenance](#input-provenance)
- [Implementation Tips](#implementation-tips)
- [Working Examples](#working-examples)

---

## Choosing a Level

Every UI shares one message loop inside `BaseUI`; the levels differ only in how much of it you write yourself.

Whatever level you pick, the object you build answers for **five roles**, and every caller reaches a role through an accessor rather than a method on the whole object:

| Accessor | Role | What a caller reaches through it |
|---|---|---|
| `ui.display` | `AnyUIDisplay` | output, answers, block markers, echo spans |
| `ui.input` | `AnyUIInput` | questions to the user, and the queue a typed message enters |
| `ui.picker` | `AnyUIPicker` | the structured choice widget |
| `ui.session` | `AnyUISession` | which conversation is open, which model answers, its meters |
| `ui.tools` | `AnyUITools` | a tool call's lifecycle and its approval state |

You write the role members your backend can serve and leave the rest to that role's inert default — see [Where the defaults live](#where-the-defaults-live). A subclass that overrides a member keeps that role: the accessor hands back the object itself, so there is no second copy of any state.

```mermaid
flowchart TB
    subgraph BaseUI["BaseUI (Core Logic)"]
        UserMsg["User Message\nsubmit_user_message()"]
        MsgQueue["Message Queue\nprocess_messages_loop()"]
        LLMResp["LLM Response\nstream_ai_response()"]
        Output["append_to_output()\n(display to user)"]
        AskUser["ask_user()\n(when approval/prompt needed)"]

        UserMsg --> MsgQueue --> LLMResp --> Output
        UserMsg --> AskUser
    end

    subgraph Implement["What subclasses implement"]
        BaseImpl["BaseUI: append_to_output(), ask_user(), run_interactive_command(), run_async()"]
        SimpleImpl["SimpleUI: print(), get_input()"]
        EventImpl["EventDrivenUI: print(), start_event_loop() + handle_incoming_message()"]
    end
```

| Level | Base class | You implement | You get for free | Best for |
|-------|------------|---------------|------------------|----------|
| **1** | `SimpleUI` | `print()`, `get_input()` | All of BaseUI, plus a default `run_async()` and `__init__` | CLI, file logging, synchronous I/O |
| **2** | `EventDrivenUI` | `print()`, `start_event_loop()` | All of SimpleUI, plus an input queue and message routing | Telegram, Discord, WhatsApp (callbacks); HTTP API, WebSocket |
| **3** | `BaseUI` | `__init__`, `append_to_output()`, `ask_user()`, `run_interactive_command()`, `run_async()` | Message loop, command handling, LLM interaction, `UIConfig`-based settings | Custom event loops, multiplexers |

**Start with `SimpleUI`**; move up only when your backend requires it. Add [`BufferedOutputMixin`](#bufferedoutputmixin-rate-limited-backends) for rate-limited backends (Telegram, Discord).

### How SimpleUI maps onto BaseUI

| BaseUI method | SimpleUI method | What SimpleUI does |
|---------------|-----------------|--------------------|
| `append_to_output(*values, sep, end)` | `print(text: str, kind: str)` | Joins values with sep/end, calls async `print()` |
| `ask_user(prompt, output_to_parent="", agent_id=None)` | `get_input(prompt: str)` | Direct pass-through |
| `run_interactive_command(cmd, shell)` | *(default)* | Shows a "not supported" message |
| `run_async()` | *(default)* | Starts `process_messages_loop()`, handles lifecycle |

So moving from `BaseUI` to `SimpleUI` drops the event loop, the lifecycle and the ~15-parameter `__init__` (one `super().__init__()` call with a `UIConfig` replaces it).

---

## Quick Start

```python
import asyncio

from zrb.builtin.llm.chat import llm_chat
from zrb.llm.presentation.ui import SimpleUI, create_ui_factory

class MyUI(SimpleUI):
    async def print(self, text: str, kind: str = "text") -> None:
        """Display output to user. Called when AI responds or system messages."""
        print(text, end="", flush=True)

    async def get_input(self, prompt: str) -> str:
        """Wait for user input. Called for chat input and tool approvals."""
        return await asyncio.to_thread(input, prompt or "You> ")

# One-line registration
llm_chat.ui_factories = [create_ui_factory(MyUI)]
# Use MyUI instead of the built-in terminal UI, not alongside it
llm_chat.include_default_ui = False
```

`print()` is the output path (AI responses, system messages); `get_input()` is the input path (user chat, approvals, prompts). Without `include_default_ui = False`, the built-in terminal UI keeps running and your UI is added next to it — see [Multiple Channels](#multiple-channels-cli--external).

---

## Level 1: SimpleUI (Request-Response)

For backends where you **control the event loop** and can **block on input**.

- **`async print(text: str, kind: str)`** — called for AI responses, system messages and errors. Receives pre-formatted text (emojis, formatting included).
- **`async get_input(prompt: str)`** — called when waiting for chat input or approvals. Blocks until input arrives; `prompt` may be empty for approvals.

Both must be `async` — see [Implementation Tips](#1-async-methods). The [Quick Start](#quick-start) is the minimal CLI.

### Example: File Logger

```python
import asyncio
from pathlib import Path
from zrb.builtin.llm.chat import llm_chat
from zrb.llm.presentation.ui import SimpleUI, create_ui_factory

class LoggingUI(SimpleUI):
    """Logs all output to file, CLI for input."""

    def __init__(self, log_file: str = "chat.log", **kwargs):
        super().__init__(**kwargs)
        self.log_path = Path(log_file)

    async def print(self, text: str, kind: str = "text") -> None:
        # Display to terminal
        print(text, end="", flush=True)
        # Append to log file
        with self.log_path.open("a") as f:
            f.write(text)

    async def get_input(self, prompt: str) -> str:
        return await asyncio.to_thread(input, prompt or "You> ")

# Extra keyword arguments go to LoggingUI.__init__
llm_chat.ui_factories = [create_ui_factory(LoggingUI, log_file="session.log")]
llm_chat.include_default_ui = False
```

### Example: Structured Logging UI

```python
import asyncio
import json
from datetime import datetime
from zrb.builtin.llm.chat import llm_chat
from zrb.llm.presentation.ui import SimpleUI, create_ui_factory

class StructuredLogUI(SimpleUI):
    """Outputs structured JSON for each message."""

    def __init__(self, output_file: str = "messages.jsonl", **kwargs):
        super().__init__(**kwargs)
        self.output_file = output_file

    async def print(self, text: str, kind: str = "text") -> None:
        record = {
            "timestamp": datetime.now().isoformat(),
            "type": "output",
            "content": text.strip()
        }
        with open(self.output_file, "a") as f:
            f.write(json.dumps(record) + "\n")

    async def get_input(self, prompt: str) -> str:
        return await asyncio.to_thread(input, prompt or "You> ")

llm_chat.ui_factories = [create_ui_factory(StructuredLogUI)]
llm_chat.include_default_ui = False
```

---

## Level 2: EventDrivenUI (Callbacks)

For backends where **messages arrive via callbacks/handlers**. You implement `print(text, kind)` (send output to your backend) and `start_event_loop()` (register handlers and start listening), both async.

Your handler passes each incoming message to **`handle_incoming_message(text)`**, which routes it:

1. If `get_input()` is blocked (an `ask_user` is waiting) → puts the text on `input_queue`, unblocking it.
2. Otherwise → submits the text as a new message to the LLM.

```mermaid
flowchart LR
    subgraph External["External Handler"]
        OnMsg["on_message(text)\n(callback)"]
    end

    subgraph EventDrivenUI["EventDrivenUI"]
        Handle["handle_incoming_message(text)"]
        Queue["input_queue\n(asyncio.Queue)"]
        GetInput["get_input()\n(blocks)"]
    end

    OnMsg --> Handle --> Queue --> GetInput
```

### Example: Telegram Bot

```python
import asyncio
from telegram.ext import Application, MessageHandler, filters
from zrb.builtin.llm.chat import llm_chat
from zrb.llm.presentation.ui import EventDrivenUI, create_ui_factory

class TelegramUI(EventDrivenUI):
    """Telegram bot using EventDrivenUI."""

    def __init__(self, bot_token: str, chat_id: int, **kwargs):
        # Store backend-specific params before super().__init__
        self.bot_token = bot_token
        self.chat_id = chat_id
        self._app = None
        super().__init__(**kwargs)

    async def print(self, text: str, kind: str = "text") -> None:
        """Send AI response to Telegram."""
        if self._app:
            # Telegram caps a message at 4096 characters
            for start in range(0, len(text), 4000):
                await self._app.bot.send_message(self.chat_id, text[start:start + 4000])

    async def start_event_loop(self) -> None:
        """Start Telegram bot and register handlers."""
        self._app = Application.builder().token(self.bot_token).build()

        async def handle(update, context):
            text = update.message.text
            # This routes automatically:
            # - If waiting for input → unblocks get_input()
            # - Otherwise → sends to LLM
            self.handle_incoming_message(text)

        self._app.add_handler(MessageHandler(filters.TEXT, handle))
        await self._app.initialize()
        await self._app.start()
        await self._app.updater.start_polling()

        # Keep running until cancelled
        while True:
            await asyncio.sleep(1)

# Register: one line
llm_chat.ui_factories = [
    create_ui_factory(TelegramUI, bot_token=BOT_TOKEN, chat_id=CHAT_ID)
]
llm_chat.include_default_ui = False  # Telegram only; omit to keep the terminal UI too
```

### Example: Discord Bot

Discord has the same shape as Telegram; only the two backend methods change. Its client runs its own loop, and remote channels cannot render terminal colours, so strip them:

```python
import discord
from zrb.llm.presentation.ui import EventDrivenUI
from zrb.util.cli.style import remove_style

class DiscordUI(EventDrivenUI):
    def __init__(self, token: str, channel_id: int, **kwargs):
        self.token = token
        self.channel_id = channel_id
        self._client = None
        super().__init__(**kwargs)

    async def print(self, text: str, kind: str = "text") -> None:
        channel = self._client.get_channel(self.channel_id) if self._client else None
        if channel:
            text = remove_style(text)
            for start in range(0, len(text), 1900):  # Discord caps a message at 2000
                await channel.send(text[start:start + 1900])

    async def start_event_loop(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        self._client = discord.Client(intents=intents)

        @self._client.event
        async def on_message(message):
            if not message.author.bot and message.channel.id == self.channel_id:
                self.handle_incoming_message(message.content)

        await self._client.start(self.token)
```

Register it exactly like the Telegram UI, with `create_ui_factory(DiscordUI, token=..., channel_id=...)`.

### HTTP API / WebSocket

An HTTP or WebSocket handler calls `handle_incoming_message()` just as a bot callback does. The built-in reference is `zrb.runner.chat.http_ui.create_http_ui_factory` (used by the FastAPI chat session runner): it subclasses `EventDrivenUI`, broadcasts `print()` output over server-sent events, and routes `handle_incoming_message()` from the request handler into an `asyncio.Queue` that `get_input()` awaits. Use it directly or copy its shape; `examples/chat-sse/` is the runnable version.

---

## Level 3: BaseUI (Full Control)

Use `BaseUI` when you need a custom `run_async()`, a real `run_interactive_command()`, low-level `append_to_output()`, or a custom multiplexer. Everything you override here is still reached by callers through the role it belongs to — `ui.display`, `ui.input`, `ui.picker`, `ui.session`, `ui.tools` — so an override is found the same way it was before the accessors existed.

```mermaid
flowchart TB
    subgraph LLMChatTask["LLMChatTask"]
        subgraph BaseUI["BaseUI (Inherit from)"]
            ProcLoop["process_messages_loop()"]
            Submit["submit_user_message()"]
            Stream["stream_ai_response()"]
            Handle["handle_*_command()"]
            Impl["YOU IMPLEMENT:\nappend_to_output()\nask_user()\nrun_interactive_command()\nrun_async()"]
        end

        subgraph ApprovalChannel["AnyApprovalChannel (Inject separately)"]
            Request["request_approval()"]
            Notify["notify()"]
        end

        ProcLoop --> Submit --> Stream --> Impl
    end
```

### What you implement

| Item | Purpose | Complexity |
|------|---------|------------|
| `__init__()` | Initialize with `ctx`, `llm_task`, `history_manager`, a `ui_config`, and a handful of others | Medium (boilerplate) |
| `append_to_output(*values, sep, end, file, flush, kind)` | Display output (`kind` defaults to `"text"`) | Low |
| `ask_user(prompt, output_to_parent="", agent_id=None)` | Block for user input; zrb passes the two keywords, so accept them | Medium |
| `run_interactive_command(cmd, shell)` | Execute shell commands | Low (or return error) |
| `run_async()` | Start and run the event loop | **High** — must manage lifecycle |

**Free:** `process_messages_loop()` (queue-based processing), `submit_user_message()`, `stream_ai_response()`, command handlers (`/help`, `/exit`, `/save`, `/load`, `/model`, `/exec`, `/yolo`), history management, and tool confirmation handling.

Three of the five you write belong to a role, and a caller reads them through it: `append_to_output` is the display role's writer, `ask_user` and `run_interactive_command` are the input role's, while `run_async` and `__init__` belong to the whole object. So `ui.display.append_to_output(...)`, `ui.input.ask_user(...)`, `ui.input.run_interactive_command(...)`, and `ui.run_async()`. `submit_user_message()` stays on `BaseUI` as the turn-level submit; a backend feeding a message in from its own loop calls `ui.input.submit_message(text, source)` instead, which queues it the way a typed line is queued.

### Customising a built-in command

Every slash command is a `handle_<name>_command(text) -> bool` method on `BaseUI`. `command_table()` binds handlers to the UI instance, so overriding one in your subclass replaces the built-in:

```python
class MyUI(SimpleUI):                       # or BaseUI, EventDrivenUI
    def handle_save_command(self, text: str) -> bool:
        name = text.removeprefix("/save").strip()
        if not name:
            return False                    # not consumed -> falls through
        my_backend.store(name, self.last_ai_response())
        return True                         # consumed -> no further handlers run
```

Return `True` when consumed, `False` to let the next handler (and finally the LLM) see it. To add a command or change priority order, override `commands.command_table()`.

### Optional methods

| Method | Default | Purpose |
|--------|---------|---------|
| `invalidate_ui()` | No-op | Redraw/refresh UI |
| `set_status_badge(key, text)` | Stores it in `status_badges` and calls `invalidate_ui()` | Show a feature's one-line state under a key the feature owns; `None` removes it. The default TUI draws `status_badges` on a line of their own above its status bar; that line keeps its row while nothing is shown, so a badge starting and stopping never moves the transcript |
| `is_turn_running` | `True` while `running_llm_task` runs, or while the `MultiUI` parent runs a turn for this child | Whether `cancel_current_turn` has a turn to stop; Esc checks it. Part of the session role, so a caller reaches it as `ui.session.is_turn_running` |
| `cancel_current_turn(reason, flush=True)` | Releases a pending confirmation, cancels `running_llm_task` and fires `Stop` with `reason`; with no turn of its own, a `MultiUI` child asks its parent to cancel the one it runs. With no turn at all, only the confirmation is released. `flush=False` releases without replaying the confirmation into the transcript, which is what the exit path passes because the transcript is being torn down | Stop the running turn, as Esc does; a feature may call it too (hands-free dictation does, on a spoken "stop"). Part of the session role, reached as `ui.session.cancel_current_turn` |
| `is_waiting_for_answer` / `is_prompt_answered_since(asked_at)` | `False` | Whether a tool approval or question is waiting, and whether the first prompt asked at or after a `time.monotonic()` time has been answered; dictation keeps a spoken "no" as an answer, and speech drops a stale approval prompt, by them. Reached as `ui.input.is_waiting_for_answer` and `ui.input.is_prompt_answered_since` |
| `on_exit()` | No-op | Cleanup on shutdown. Called synchronously — schedule async cleanup with `asyncio.ensure_future(...)` |
| `record_submitted_message(text)` | No-op | Called from `submit_user_message` with every message the user submits; the default TUI appends it to the history `↑` recalls across sessions |
| `ask_user_choice(spec, agent_id=None)` | Formats the spec as numbered text and delegates to `ask_user` | Override for an arrow-key-selectable widget. `spec` is a `ChoiceSpec` (`question`, `options` as `ChoiceOption`s with `label`, `description` and `recommended`, `context` — the few facts needed to answer, which the default panel renders above the question — `multi_select`, `header`, and `index`/`total` for "Question 2 of 3"); both `TypedDict`s come from `zrb.llm.presentation.ui.any_ui`. Return the chosen label, comma-joined labels for multi-select, or free text |
| `stream_to_parent()` | Calls `append_to_output` | For multiplexed UIs |
| `track_echo_span(entry, echo)` / `redraw_echo(entry)` / `remove_echo(entry)` | No-ops (the default TUI splices its own output buffer) | Keep a queued message's echoed line in step with the message: record where it landed on submit, rewrite it after an edit, take it out when `Ctrl+X` drops the message. `BaseUI` fans all three out to every child of a `MultiUI`, since each child holds its own echo. A class implementing `AnyUI` directly must define all three |
| `_get_output_field_width()` | None | Custom text width for formatting (read by the diff/markdown formatters through the public `output_field_width` property) |
| `record_tool_call_block(collapsed, full)` | Falls back to `append_to_output(collapsed, end="", kind="tool_call")` | Print a tool-call/result line that a toggle-capable UI can later expand in place |
| `mark_thinking_block_start()` | No-op | Record where a live thinking block begins, so it can be collapsed once it ends |
| `collapse_thinking_block(collapsed, full)` | No-op | Collapse the block opened by `mark_thinking_block_start()`; the thinking text still reaches the UI via the normal `append_to_output` stream |
| `send_queued_messages_now()` | `BaseUI` and `MultiUI` run the ladder; a UI with no queue reports `NOTHING_MOVED` | Deliver the queued messages into the running turn on demand — the default TUI's `Ctrl+G`. Returns a `DeliveryReport` from `zrb.llm.presentation.ui.base.queue_delivery` (`DELIVERED_EARLY`, `DELIVERED_PARTIAL`, `FELL_BACK_TO_CANCEL`, `WAITING_ON_DIALOG` or `NOTHING_MOVED`, plus how many messages moved); the ladder waits while a dialog owns the input, else steers into the live run, else interrupts the turn. It takes *everything* queued, since the user asked: no edit hold, no grace. See [ADR-0076](../adr/adr-0076.md). Reached as `ui.input.send_queued_messages_now` |
| `submit_message(text, source=KEYBOARD_INPUT)` / `submit_user_message(task, text, source=KEYBOARD_INPUT)` | Queues the text for the next turn | Feed a message in from your backend. It always joins the queue and stays editable there; a turn that is already running takes it at its next checkpoint, once it is neither being edited nor inside its one-second grace. `source` is the turn's [input provenance](#input-provenance) |
| `submit_message_now(text, source=None, may_interrupt=True)` | Submits, then asks the ladder for the ready entries | Submit and hand the message to the running turn at its earliest safe model request — hands-free speech's path, which passes `may_interrupt=False` so a spoken message never stops work. It skips the grace for *its own* new entry only: a message being edited, or another draft inside its grace, still waits. `Ctrl+G` is the only caller that drains everything |
| `deliver_queued_messages_early()` | `BaseUI` and `MultiUI` run the ladder; any other UI reports `NOTHING_MOVED` | The checkpoint's own call: the run loop asks the UI at each checkpoint to deliver the ready entries, interrupting nothing. A backend that keeps a queue of its own overrides it to get mid-turn delivery without a key press. Reached as `ui.input.deliver_queued_messages_early` |
| `submit_answer(text)` | Submits `text` as a message (`EventDrivenUI` and the default TUI answer the pending prompt instead) | Answer the pending approval or question; `TriggerReply` uses it |
| `is_waiting_for_choice` / `pending_answer_since` | `False` / `None` | Whether the pending prompt is a multiple-choice question rather than an approval, and the `time.monotonic()` time it appeared. A UI that returns `None` gets no timed `TriggerReply` answers |
| `begin_side_question(question)` | Echoes the question into the transcript, flagged as not saved to history | Show a `/btw` side question while its answer is on the way, and return a token naming it. Override this and the three methods below to put it somewhere other than the transcript — the terminal UI fills a panel above the input instead, where `Enter` or `Esc` closes it and gives the input its focus back without sending the draft it holds |
| `end_side_question(answer, request=None)` | Renders the answer into the transcript | Show the finished answer. `request` is the token from `begin_side_question`: a UI that shows one question at a time drops an answer whose question it has moved past, so a slow answer cannot land under a newer question |
| `fail_side_question(message, request=None)` | Writes the error into the transcript | Report a side question that could not be answered |
| `cancel_side_question(request=None)` | Writes `[Cancelled]` | Note that a side question was cancelled, and close whatever showed it |

`record_tool_call_block`, `mark_thinking_block_start` and `collapse_thinking_block` are declared by `AnyUI` and called directly; `BaseUI` and `UIStateDefaultsMixin` supply the defaults — override them only for collapsible tool-call/thinking blocks (like the default TUI's `Ctrl+O`).

### The input and tools roles: `ui.input` and `ui.tools`

The last two roles are accessors too. `ui.input` — typed `AnyUIInput` — is where a question is asked and where a typed message enters the queue. `ui.tools` — typed `AnyUITools` — is a tool call's lifecycle and its approval state. Both hand back the UI itself in every UI zrb ships: `BaseUI` answers for them, `MultiUI` fans out to its children, `BufferedUI` forwards to the UI it wraps, `StdUI` takes the inert defaults. A subclass that overrides one of these members keeps answering for it.

| `ui.input` member | What it is |
|---|---|
| `ask_user(prompt, output_to_parent="", agent_id=None)` | Ask a free-text question and return the answer |
| `run_interactive_command(cmd, shell=False)` | Run a command with the real terminal attached |
| `submit_message(text, source)` / `submit_message_now(text, source=None, may_interrupt=True)` / `withdraw_message(text, source)` | Queue a message, queue and deliver it, or take it back while it is still unread |
| `send_queued_messages_now()` / `deliver_queued_messages_early()` | Run the delivery ladder on demand, or hand the ready entries to the current checkpoint |
| `is_waiting_for_answer` / `is_prompt_answered_since(asked_at)` | Whether a prompt is pending, and whether the one asked at or after `asked_at` has been answered |
| `pending_answer_since` | The `time.monotonic()` time the pending prompt appeared, or `None` when nothing is pending or the UI cannot date it. A word spoken before it is not an answer to it, so a "yes" said to nothing never approves a call that appeared meanwhile; `MultiUI` reports the earliest of its children's prompts |
| `submit_answer(text)` | Answer the pending prompt with *text*; with none pending, submit it as a message. Hands-free dictation delivers a spoken answer this way, and `MultiUI` routes it to the child holding the prompt |
| `record_submitted_message(text)` | Remember a submitted message, for the default TUI's `↑` recall |
| `take_pending_attachments()` | Hand over, and clear, the attachments collected for the next message |

| `ui.tools` member | What it is |
|---|---|
| `start_tool_call(tool_name, tool_call_id)` / `end_tool_call(tool_call_id=None)` | Note that a call started or finished; the default TUI keeps its status-bar timer by them. `None` ends every call |
| `tool_call_handler` | The `ToolCallHandler` holding this UI's policies, argument formatters and response handlers, or `None` |
| `yolo` | Auto-approval state: `False`, `True`, or the set of auto-approved tool names. `BaseUI` adds the setter |
| `cancel_pending_confirmations(flush=True)` | Release an `ask_user` blocked on a tool confirmation; `flush=False` skips writing buffered output on the exit path |

A caller typed against `AnyUI` reaches all of them this way. A class implementing `AnyUI` directly must supply the five accessors — `display`, `input`, `picker`, `session`, `tools` — or mix in `UIStateDefaultsMixin`, which supplies each one (handing the object back) plus an inert default for every member a UI leaves out.

### State every `AnyUI` must define

`BaseUI` implements these. A class implementing `AnyUI` directly must define them too, or mix in `UIStateDefaultsMixin` (from `zrb.llm.presentation.ui.fallback.state_defaults`) for inert defaults:

| Member | What it is |
|---|---|
| `is_thinking` (read/write) | Whether the assistant is producing a response. Mid-turn messages are queued with a ⏳ marker. Part of the session role, so a caller reaches it as `ui.session.is_thinking` |
| `multi_ui_parent` (read/write) | The `MultiUI` this UI is a child of, or `None`. A child hands submitted messages to its parent |
| `is_local` | Whether the user driving this UI sits at the machine zrb runs on. The default is `True`; a channel driven over a network — the web chat, Telegram — returns `False`, so a command that acts on local hardware (the screen, the camera) refuses instead of capturing a machine its user cannot see |
| `background_tasks` | A set keeping fire-and-forget tasks referenced. Return the same set every time; callers `.add` and `.discard` on it. Part of the session role |
| `flush_to_parent()` | Write anything buffered to the delegating parent UI. A no-op for a UI that streams directly |

### The session role: `ui.session`

`ui.session` is how a caller reads the conversation without depending on the whole UI object: which conversation is open, which model answers, whether a turn is running, the history and snapshot managers, and the token meters. `AnyUISession` in `zrb.llm.presentation.ui.any_ui.session` is that narrow contract, so a helper that only needs the model can be typed against it.

The accessor returns the UI itself. Every UI in zrb answers for the role on the object — `BaseUI` holds the state, `MultiUI` reads it off its primary child, `BufferedUI` forwards the conversation name and the usage meter to the UI it wraps and takes the inert defaults for the rest, `StdUI` takes those defaults throughout — so a subclass that overrides one of these members keeps answering for it, and there is no second copy of the state to drift.

| Member | What it is |
|---|---|
| `llm_task` (read/write) | The `LLMTask` driving this UI, or `None` |
| `model` / `small_model` / `multimodal_model` (read/write) | The model answering, and the `/model small ...` and `/model multimodal ...` overrides |
| `conversation_session_name` (read/write) | The conversation this UI is attached to; empty when it tracks none |
| `plan_mode_active` (read/write) | Whether `/plan` is on |
| `is_thinking` (read/write) | Whether the assistant is producing a response |
| `is_turn_running` / `cancel_current_turn(reason, flush=True)` | Whether a turn is running that can be stopped, and the stop itself (see [Optional methods](#optional-methods)) |
| `history_manager` / `snapshot_manager` | The conversation history, and the filesystem snapshots `/rewind` uses, or `None` |
| `accumulate_usage(usage, context_usage=None)` / `reset_context_usage()` | Fold one run's token totals into the session meter, and forget the context size after `/compress` |
| `background_tasks` | The set keeping fire-and-forget tasks referenced |
| `update_system_info()` | Refresh the system and repository status line after a turn |

### Where the defaults live

Each role's inert default is a module of its own, beside the contract it answers for:

| Module | Class | The role it answers |
|---|---|---|
| `zrb.llm.presentation.ui.fallback.defaults.display` | `UIDisplayDefaults` | writes nothing; the three that do write go through `append_to_output` |
| `zrb.llm.presentation.ui.fallback.defaults.input` | `UIInputDefaults` | keeps no queue: a message handed to it goes nowhere, and a prompt reports absence |
| `zrb.llm.presentation.ui.fallback.defaults.picker` | `UIPickerDefaults` | renders a choice as numbered text through `ask_user` |
| `zrb.llm.presentation.ui.fallback.defaults.session` | `UISessionDefaults` | tracks no conversation: no model, no history, no snapshots, no turn |
| `zrb.llm.presentation.ui.fallback.defaults.tools` | `UIToolsDefaults` | shows no tool call and never auto-approves |

`UIStateDefaultsMixin` (`zrb.llm.presentation.ui.fallback.state_defaults`) is what a host inherits: all five parts plus `multi_ui_parent`, the one member no role owns. `StdUI`, `BufferedUI` and `MultiUI` take it in full, and a host that implements a member for real wins over it on MRO.

A host that keeps one role for real can take only the parts it still needs:

```python
from zrb.llm.presentation.ui.fallback.defaults import UIDisplayDefaults, UISessionDefaults
```

Both parts are ordinary classes with no `__init__` and no state of their own beyond what a setter shadows per instance, so mixing in two of them is the same act as mixing in the whole set. What a part cannot do is answer a role you hand back to yourself: if `ui.tools` returns the UI, that UI must answer the tools role — either with its own members or by taking `UIToolsDefaults`.

The rule the split enforces, by test: **every abstract member of a role has an inert default here, except the five a host must write** — `append_to_output`, `stream_to_parent`, `ask_user`, `run_interactive_command` and `ask_user_choice`. Add a twelfth member to `AnyUIInput` without a default and `test_every_role_member_has_an_inert_default_unless_the_host_must_write_it` fails with its name, instead of the first UI that keeps no state raising `AttributeError` at the moment it is asked.


### Example: WebSocketUI

A `BaseUI` subclass gives full control over message transport and lifecycle. Here is a minimal WebSocket backend:

```python
import asyncio
import json
from websockets.asyncio.server import serve
from zrb.llm.presentation.ui import BaseUI, UIConfig
from zrb.builtin.llm.chat import llm_chat

class WebSocketUI(BaseUI):
    """WebSocket UI with full control."""

    def __init__(self, websocket, **kwargs):
        super().__init__(**kwargs)
        self.ws = websocket
        self._input_queue: asyncio.Queue[str] = asyncio.Queue()

    def append_to_output(self, *values, sep=" ", end="\n", **kwargs):
        """Send output to WebSocket."""
        text = sep.join(str(v) for v in values) + end
        # Schedule async send
        asyncio.create_task(self.ws.send(text))

    async def ask_user(
        self, prompt: str, output_to_parent: str = "", agent_id: str | None = None
    ) -> str:
        """Wait for user input via WebSocket."""
        if prompt:
            await self.ws.send(f"❓ {prompt}")
        return await self._input_queue.get()

    async def run_interactive_command(self, cmd, shell=False):
        """Shell commands not supported."""
        await self.ws.send("⚠️ Shell commands not supported in WebSocket mode")
        return 1

    async def run_async(self) -> str:
        """Run message loop and WebSocket listener."""
        # Start the message processing loop
        self.process_messages_task = asyncio.create_task(
            self.process_messages_loop()
        )

        # Send initial message if provided
        if self.initial_message:
            self.submit_user_message(self.llm_task, self.initial_message)

        # Listen for WebSocket messages
        async def receive_messages():
            async for msg in self.ws:
                try:
                    data = json.loads(msg)
                    if data.get("type") == "user_input":
                        await self._input_queue.put(data["content"])
                except json.JSONDecodeError:
                    await self.ws.send("❌ Invalid JSON")

        receive_task = asyncio.create_task(receive_messages())
        try:
            while True:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            pass
        finally:
            receive_task.cancel()
            self.process_messages_task.cancel()
        return self.last_output

# Server setup
async def handle_connection(websocket):
    ui = WebSocketUI(
        websocket=websocket,
        ctx=...,  # Your context
        llm_task=llm_chat,
        history_manager=...,  # Your history manager
        ui_config=UIConfig(yolo_xcom_key="yolo", assistant_name="AI"),
    )
    await ui.run_async()

async def main():
    async with serve(handle_connection, "localhost", 8765):
        await asyncio.Future()  # Run forever
```

---

## BufferedOutputMixin (Rate-Limited Backends)

Streaming sends one API call per token chunk, which trips message-rate limits (Telegram: ~30 messages/sec, Discord: ~5 messages/sec). `BufferedOutputMixin` batches output and flushes it periodically — "H", "e", "l", "l", "o" become one `send 'Hello'` call. It also drops spinner/progress fragments that would otherwise repeat in a chat channel.

Starting from the [Telegram example](#example-telegram-bot), four changes add buffering:

```python
import asyncio
from zrb.llm.presentation.ui import EventDrivenUI, BufferedOutputMixin

class TelegramUI(EventDrivenUI, BufferedOutputMixin):
    def __init__(self, bot_token: str, chat_id: int, **kwargs):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self._app = None
        EventDrivenUI.__init__(self, **kwargs)
        # 1. Initialize buffering (0.3s interval, 3000 char max)
        BufferedOutputMixin.__init__(self, flush_interval=0.3, max_buffer_size=3000)

    async def print(self, text: str, kind: str = "text") -> None:
        # 2. Buffer output instead of sending it at once
        self.buffer_output(text)

    async def send_buffered(self, text: str) -> None:
        # 3. The mixin calls this hook with each flushed batch
        if self._app:
            await self._app.bot.send_message(self.chat_id, text)

    async def start_event_loop(self) -> None:
        ...  # build and start the bot as before, then:
        await self.start_flush_loop()  # 4. Flush periodically
        while True:
            await asyncio.sleep(1)

    def on_exit(self):
        # on_exit is called synchronously; schedule the final flush
        asyncio.ensure_future(self.stop_flush_loop())
```

| Parameter | Default | Description |
|-----------|---------|-------------|
| `flush_interval` | 0.5, from `ZRB_LLM_UI_FLUSH_INTERVAL` (milliseconds, default `500`) | Seconds between flushes |
| `max_buffer_size` | 2000, from `ZRB_LLM_UI_MAX_BUFFER_SIZE` | Characters before a forced flush |

---

## UIConfig

`UIConfig` is **the** UI configuration object: `BaseUI.__init__` takes one `ui_config: UIConfig | None` parameter (not 25 individual ones), and every concrete UI (`SimpleUI`, `EventDrivenUI`, the built-in TUI, the web UI) is built from it. Each field defaults from its `CFG.LLM_UI_COMMAND_*` env twin ([env-vars.md](../configuration/env-vars.md)), read lazily so a `zrb_init.py` change still wins — so every UI backend agrees on the shipped command aliases.

```python
from zrb.builtin.llm.chat import llm_chat
from zrb.llm.presentation.ui import UIConfig, create_ui_factory

# Bundle all configuration in one object
config = UIConfig(
    # Identity
    assistant_name="MyBot",

    # Commands (customize or disable)
    exit_commands=["/quit", "/bye", "/stop"],
    info_commands=["/help", "/?"],

    # Disable specific commands
    exec_commands=[],  # No shell access
)

# Pass to factory
llm_chat.ui_factories = [create_ui_factory(MyUI, ui_config=config)]
```

| Field | Default | Description |
|-------|---------|-------------|
| `assistant_name` | `CFG.LLM_ASSISTANT_NAME` | Name shown in prompts |
| `ascii_art` | `CFG.LLM_ASSISTANT_ASCII_ART` | Banner art |
| `jargon` | `CFG.LLM_ASSISTANT_JARGON` | Tagline |
| `greeting` | `"{LLM_ASSISTANT_NAME}\n{LLM_ASSISTANT_JARGON}"` | Greeting shown at start |
| `exit_commands` | `CFG.LLM_UI_COMMAND_EXIT` | Commands to exit |
| `info_commands` | `CFG.LLM_UI_COMMAND_INFO` | Show help |
| `save_commands` | `CFG.LLM_UI_COMMAND_SAVE` | Save conversation |
| `load_commands` | `CFG.LLM_UI_COMMAND_LOAD` | Load conversation |
| `attach_commands` | `CFG.LLM_UI_COMMAND_ATTACH` | Attach files |
| `rewind_commands` | `CFG.LLM_UI_COMMAND_REWIND` | Rewind to a previous turn |
| `redirect_output_commands` | `CFG.LLM_UI_COMMAND_REDIRECT_OUTPUT` | Copy/save the last response |
| `yolo_toggle_commands` | `CFG.LLM_UI_COMMAND_YOLO_TOGGLE` | Toggle auto-approve |
| `set_model_commands` | `CFG.LLM_UI_COMMAND_SET_MODEL` | Switch model |
| `set_commands` | `CFG.LLM_UI_COMMAND_SET` | Set a config value or live model slot |
| `exec_commands` | `CFG.LLM_UI_COMMAND_EXEC` | Run shell commands |
| `btw_commands` | `CFG.LLM_UI_COMMAND_BTW` | Side-channel message |
| `plan_commands` | `CFG.LLM_UI_COMMAND_PLAN_TOGGLE` | Toggle plan mode |
| `copy_commands` | `CFG.LLM_UI_COMMAND_COPY` | Copy the transcript |
| `clear_commands` | `CFG.LLM_UI_COMMAND_CLEAR` | Start a new session |
| `summarize_commands` | `CFG.LLM_UI_COMMAND_SUMMARIZE` | Summarize/compress history |
| `is_yolo` | `False` | Auto-approve: `True` for all tools, or a `frozenset` of tool names (e.g. `frozenset({"Write", "Edit"})`) for selective. `create_ui_factory` overwrites it with the run's yolo state (the task's `yolo`, i.e. `zrb llm chat --yolo ...`) |
| `yolo_xcom_key` | `"yolo"` | xcom key the session reads/writes when yolo is toggled at run time |
| `show_ollama_models` | `CFG.LLM_SHOW_OLLAMA_MODELS_ENABLED` | Whether the model picker lists local Ollama models |
| `show_pydantic_ai_models` | `CFG.LLM_SHOW_PYDANTIC_AI_MODELS_ENABLED` | Whether the model picker lists models known to pydantic-ai |
| `conversation_session_name` | `""` | Session name (empty = random). `create_ui_factory` overwrites it with the run's session name |

`/clear` starts a new session by giving the UI a fresh `conversation_session_name` and calling `BaseUI.reset_transcript()`. The base does nothing there; a `BaseUI` subclass that keeps its own transcript (a buffer, a page) overrides it to empty that surface.

Set a command list to `[]` to disable that command. An `LLMChatTask` (`llm_chat` included) exposes the same object as a settable `ui_config` property — see [LLM Component Collections](../configuration/llm-collections.md#3-per-task--instance-arguments--override-one-host).

---

## create_ui_factory()

`LLMChatTask` calls each UI factory with these keyword arguments (the ninth, `custom_commands`, is passed in an interactive session), and accepts either one UI or a list of UIs back:

```python
def factory(
    ctx: AnyContext,              # Task context
    llm_task: LLMTask,            # LLM task instance
    history_manager: HistoryManager,  # History manager
    ui_commands: dict,            # Command configuration
    initial_message: str,         # First message (if any)
    initial_conversation_name: str,  # Session name
    initial_yolo: "bool | frozenset[str]",  # Auto-approve mode (True/False, or a set of tool names for selective auto-approve)
    initial_attachments: list,    # Files to attach
    custom_commands: list | None = None,  # Resolved custom slash commands
) -> BaseUI:
    ...
```

Writing that by hand means building a `UIConfig` and merging `ui_commands` into it yourself. `create_ui_factory()` does it for you:

```python
from zrb.llm.presentation.ui import create_ui_factory, UIConfig

# One-line registration with automatic parameter mapping
config = UIConfig(assistant_name="MyBot")
llm_chat.ui_factories = [
    create_ui_factory(MyUI, ui_config=config, bot_token=TOKEN, chat_id=12345)
]
```

It (1) copies your `UIConfig` and stamps the run's yolo state and session name on it, (2) merges `ui_commands` from the task configuration, and (3) passes the standard arguments plus extra kwargs (`bot_token`, `chat_id`) to `MyUI.__init__()`.

---

## Multiple Channels (CLI + External)

The built-in terminal UI runs whenever `include_default_ui` is `True` (the default), so any UI you register runs **alongside** it. Register with `append_ui_factory()` (or `append_ui()` for an instance) so you keep factories already registered, and add an approval channel with `append_approval_channel()`:

```python
from zrb.builtin.llm.chat import llm_chat
from zrb.llm.presentation.ui import create_ui_factory

# Default terminal UI is used automatically; add Telegram on top
llm_chat.append_ui_factory(
    create_ui_factory(TelegramUI, bot_token=BOT_TOKEN, chat_id=CHAT_ID)
)

# Tool approvals go to Telegram
llm_chat.append_approval_channel(TelegramApprovalChannel(bot, CHAT_ID))
```

Once an approval channel is set, tool approvals go to the channels you added instead of the UI's own prompt. To let several answer, add each one; `TerminalApprovalChannel(ui)` routes approvals through a UI instance you hold.

The framework then wraps them automatically:

| Class | Module | Behavior |
|-------|--------|----------|
| `MultiUI` | `zrb.llm.presentation.ui` | **Output** broadcasts to all UIs; **input** waits for the first response from any channel |
| `MultiplexApprovalChannel` | `zrb.llm.capabilities.approval` | First approval response wins (CLI or external) |

### The primary child

One child is the **primary** — `MultiUI(uis, main_ui_index=0)` picks it, defaulting to the first. The primary runs the main event loop, and `MultiUI` reads these state members off it only:

| Member | What `MultiUI` uses it for |
| --- | --- |
| `snapshot_manager` | Taking a filesystem snapshot before each turn, so `/rewind` works |
| `history_manager` | Loading the message count that a rewind restores to |
| `conversation_session_name` | Naming the session a turn runs under |
| `plan_mode_active` | Reading *and writing* the `/plan` badge as the agent switches mode mid-run |
| `small_model` / `multimodal_model` | Binding the `/model small ...` and `/model multimodal ...` overrides for the run |
| `last_output` | Reporting the session's final answer when a turn produced no result data |

All but `last_output` are the session role, reached as `ui.session`; `last_output` is the display role. Both carry inert `None`/`False`/`""` defaults from `UIStateDefaultsMixin` (real ones from `BaseUI`). So a UI that keeps none of this state **works as a secondary child, but disables snapshots, rewind and plan mode as the primary**. If yours goes in the `main_ui_index` slot, implement them for real — or keep the terminal UI primary and add yours alongside. A primary with its own `snapshot_manager` should build it with a callable returning the current `conversation_session_name` (as `BaseUI` does), or set the manager's `session_name` on every change; otherwise rewind stays on the session's starting conversation.

### Optional enrichment hooks

`AnyUI` and the roles it hands out declare these as abstract methods, and every caller invokes them directly. The defaults in the table live in `BaseUI` and `UIStateDefaultsMixin`, so a UI built on either overrides only the hooks it renders better; a class that implements `AnyUI` without them must define every hook itself. `MultiUI` forwards each one to all of its children; a child that does not override a hook gets the default, which is why a Telegram channel can ignore block-collapsing and still receive everything through `append_to_output`:

| Hook | Fired when | Default |
| --- | --- | --- |
| `accumulate_usage(usage, context_usage=None)` | A run reports token totals — needed for a session token meter | No-op |
| `reset_context_usage()` | `/compress` compacted the history, so the meter's context size is stale until the next run | No-op |
| `append_markdown(markdown_text)` | Markdown reaches the pane (the assistant's answer, or a markdownish user paste) | Renders the text and writes it with `append_to_output` |
| `append_answer(markdown_text)` | The turn's answer, the text the reader keeps — a channel that lays a run's output out in a column renders it there, so it stays where the streamed copy was instead of jumping to the margin | Calls `append_markdown` |
| `mark_text_block_start()` | The assistant begins a text block | No-op |
| `collapse_text_block(collapsed, full)` | A text block ends without being settled, with a short and a full form — the run's final text block, and also a draft a new model response replaced, so it can fire more than once in a run | No-op, returns `None` |
| `settle_text_block(source)` | A text block ends because a tool call (or another part) follows, not because the turn answered — render `source`, the block's own text, in full instead of collapsing it; the final reply follows through `append_answer`. The column the block was streamed at arrives separately, through `set_stream_indentation` | No-op: the streamed copy stays |
| `set_stream_indentation(indent)` | The run's streamed lines wrap at this column (five spaces in the default layout). `settle_text_block` puts the settled prose there so it stays where the reader was reading. The default UI starts at that five-space column, so a replayed answer lands there before any run has reported its own | No-op: the channel keeps its own layout |
| `mark_thinking_block_start()` | The assistant begins a reasoning block | No-op |
| `collapse_thinking_block(collapsed, full)` | That reasoning block ends | No-op, returns `None` |
| `start_tool_call(tool_name, tool_call_id)` | A tool call is about to execute — a child records the running tool for its status-bar timer | No-op |
| `end_tool_call(tool_call_id)` | That tool call finished — a child clears its running-tool timer; `tool_call_id` is `None` at run end and turn start, where every active call is cleared | No-op |
| `record_tool_call_block(collapsed, full)` | A tool call and its result are printed | Writes the collapsed line with `append_to_output(collapsed, end="", kind="tool_call")` |
| `replay_history(messages)` | A conversation is replayed on resume | Writes the history as plain text with `append_to_output` |
| `update_system_info()` | A turn ended and the child should refresh its system/repository status line (a coroutine) | No-op |
| `record_submitted_message(text)` | The user submitted a message | No-op |
| `take_pending_attachments()` | A message is about to be queued and collects the attachments every UI holds | Returns `[]` |
| `track_rendered_echo(entry, header)` | A user message whose body was rendered as Markdown is echoed, so the UI can record where the echo landed | No-op |
| `redraw_echoes(entries)` | Queued messages were just delivered into the running turn, so their echoed lines change marker | No-op |
| `deliver_queued_messages_early()` | The run loop reaches a checkpoint | Reports `NOTHING_MOVED` |
| `set_status_badge(key, text)` | A feature sets or clears its one-line status badge | No-op |

Three more hooks are not declared on `AnyUI`, because a UI that has them behaves differently from one that does not, not merely less. The run asks each UI whether it offers them:

| Hook | Fired when | A UI without it |
| --- | --- | --- |
| `update_tool_prepare(key, text)` | A tool call is being prepared | The stream prints its own `\r`-animated "Prepare tool parameters" line |
| `update_shell_output(key, text)` | A running shell command emits output | The command's output is printed live, line by line |
| `finish_shell_output(key, collapsed, full)` | That shell command completes | Same: together with `update_shell_output`, the pair turns the output into one collapsible line |

---

## Approval Channels

For tool confirmations, implement `AnyApprovalChannel`:

```python
from zrb.llm.capabilities.approval import AnyApprovalChannel, ApprovalContext, ApprovalResult

class TelegramApprovalChannel(AnyApprovalChannel):
    """Send approval requests to Telegram."""

    def __init__(self, bot, chat_id: int):
        self.bot = bot
        self.chat_id = chat_id

    async def request_approval(self, context: ApprovalContext) -> ApprovalResult:
        """Ask user to approve tool execution."""
        from zrb.util.cli.style import remove_style

        # Show tool info
        msg = (
            f"🔧 Tool Request\n"
            f"Name: {context.tool_name}\n"
            f"Args: {context.tool_args}\n"
            f"\nApprove? (y/n)"
        )
        await self.bot.send_message(self.chat_id, remove_style(msg))

        # Wait for response (you need to implement this)
        response = await self._wait_for_response()
        approved = response.lower() in ("y", "yes", "")

        return ApprovalResult(
            approved=approved,
            message="Approved" if approved else "Denied"
        )

    async def notify(self, message: str, context: ApprovalContext | None = None) -> None:
        """Send notification to user."""
        from zrb.util.cli.style import remove_style
        await self.bot.send_message(self.chat_id, remove_style(message))

# Register
llm_chat.approval_channels = [TelegramApprovalChannel(bot, CHAT_ID)]
```

| `AnyApprovalChannel` method | Purpose |
|--------|---------|
| `request_approval(context)` | Ask user to approve/deny tool execution |
| `notify(message, context)` | Send informational message |

| `ApprovalContext` field | Description |
|-------|-------------|
| `tool_name` | Name of the tool to execute |
| `tool_args` | Arguments passed to the tool |
| `tool_call_id` | Identifier for the specific tool call (required) |
| `session_id` | Session identifier (optional) |
| `conversation_id` | Conversation identifier (optional) |
| `user_id` | User identifier (optional) |
| `extra` | Extra metadata dict (optional) |

| `ApprovalResult` field | Description |
|-------|-------------|
| `approved` | Whether the call may run |
| `message` | Reason shown with the decision (optional) |
| `override_args` | Replacement tool arguments, for an "edit then approve" flow (optional) |

`ApprovalResult.to_pydantic_result()` converts a result to pydantic-ai's `ToolApproved` / `ToolDenied`, for code that drives an agent run directly. `resolve_approval_channel(channels)` from `zrb.llm.capabilities.approval` turns a list into one channel the way the task does: `None` for an empty list, the channel itself for one, a `MultiplexApprovalChannel` for more.

When a result carries `override_args`, the call runs with them, and the model sees a note appended to the tool result: `[SYSTEM NOTE] The user edited this tool call's arguments before it ran.`, followed by the changed arguments. The call in history still shows what the model wrote, so without the note the result would not match its request.

Built-in channels: `TerminalApprovalChannel` (terminal confirmation through a UI instance) and `NullApprovalChannel` (auto-approves everything — YOLO mode):

```python
from zrb.llm.capabilities.approval import NullApprovalChannel

# Auto-approve all tool calls
llm_chat.approval_channels = [NullApprovalChannel()]
```

Or turn YOLO on for one run: `zrb llm chat --yolo true` (or a comma-separated tool list, e.g. `--yolo Write,Edit`).

---

## Input Provenance

Every user turn can carry where it came from. The model sees it in its live context as `Input: user via <channel>`; for a transcription, it also gets a warning to verify names, paths and commands before acting on them.

`InputProvenance(channel, modality="text", transcription=False)` comes from `zrb.llm.contracts.shared.input_source`, with three ready-made values:

| Value | Used by |
|---|---|
| `KEYBOARD_INPUT` | The terminal, and `submit_user_message`'s default |
| `WEB_INPUT` | The web chat |
| `DICTATION_INPUT` | Dictation (`microphone/dictation`, a transcription) |

Pass your own to label a backend: `ui.submit_message(text, source=InputProvenance("telegram"))`, or `handle_incoming_message(text, source)` in an `EventDrivenUI`. A trigger labels a turn by yielding a `TriggerInput(text, attachments, source)`. Without a source, `submit_message` and a trigger's turn are labeled `keyboard`, while `submit_message_now` and `handle_incoming_message` send no provenance line.

---

## Implementation Tips

### 1. Async methods

`print()` and `get_input()` **must be async**. The base class schedules `print()` whenever `append_to_output()` is called, which may happen from a sync context.

```python
# CORRECT - async methods
class MyUI(SimpleUI):
    async def print(self, text: str, kind: str = "text") -> None:  # ✓ async
        await some_async_send(text)

    async def get_input(self, prompt: str) -> str:  # ✓ async
        return await asyncio.to_thread(input, prompt)

# WRONG - sync methods will cause issues
class BadUI(SimpleUI):
    def print(self, text: str) -> None:  # ✗ Not async
        print(text)
```

### 2. Strip ANSI codes for remote UIs

Telegram, Discord and similar don't render terminal ANSI codes:

```python
from zrb.util.cli.style import remove_style

async def print(self, text: str, kind: str = "text") -> None:
    clean_text = remove_style(text)  # Strip ANSI codes
    await self.bot.send_message(self.chat_id, clean_text)
```

### 3. Time out remote input

```python
# In an EventDrivenUI subclass
async def get_input(self, prompt: str) -> str:
    try:
        # Timeout after 5 minutes
        return await asyncio.wait_for(super().get_input(prompt), timeout=300)
    except asyncio.TimeoutError:
        return "cancel"  # Or raise to abort
```

### 4. One UI instance per user in multi-user backends

```python
# Per-user session storage
sessions: dict[int, EventDrivenUI] = {}

async def on_message(update, context):
    user_id = update.message.from_user.id

    # Get or create session
    if user_id not in sessions:
        sessions[user_id] = MyUI(
            ctx=ctx,
            llm_task=llm_chat,
            history_manager=history_manager,
            # ...
        )
        asyncio.create_task(sessions[user_id].run_async())

    # Route message to correct session
    sessions[user_id].handle_incoming_message(update.message.text)
```

---

## Working Examples

| Example | Location | Level | Pattern |
|---------|----------|-------|---------|
| Minimal CLI | `examples/chat-minimal-ui/` | 1 | SimpleUI |
| Telegram Bot | `examples/chat-telegram/` | 2 | EventDrivenUI + BufferedOutputMixin |
| Telegram + CLI | `examples/chat-telegram/` | 2+ | Multi-UI (dual mode) |
| HTTP API (SSE) | `examples/chat-sse/` | 2 | EventDrivenUI, CLI + SSE dual mode |

🔖 [Documentation Home](../README.md) > [LLM](./) > Custom UI
