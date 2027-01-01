# Minimal UI Example

Docs: [Custom UI](../../docs/agent/custom-ui.md)

This example demonstrates the **simplest** way to create a custom UI backend for Zrb's LLM Chat using `SimpleUI`. You only implement **2 methods** — `print()` and `get_input()` — and `SimpleUI` handles the message loop, command processing, and tool approvals for you.

See [`zrb_init.py`](zrb_init.py) for the full implementation.

## Extension Levels

Zrb provides several levels for extending the chat UI, in increasing order of control (and effort). Pick the lowest level that fits your backend:

```mermaid
flowchart TB
    AnyUI["AnyUI<br/>The whole contract - tool confirmations outside a chat loop"]
    Level1["Level 1: SimpleUI<br/>THIS EXAMPLE - print() + get_input()"]
    Level2["Level 2: EventDrivenUI<br/>print() + start_event_loop() (Telegram/Discord/HTTP/WebSocket)"]
    Level3["Level 3: BaseUI<br/>Override what you change - custom architectures"]
    Level4["Level 4: UI<br/>Default terminal TUI (prompt_toolkit)"]

    AnyUI --> Level1 --> Level2 --> Level3 --> Level4
```

| Level | Base Class | Implement | Best for |
|-------|------------|-----------|----------|
| — | `AnyUI` | The whole contract | Tool confirmations outside a chat loop |
| **1** | `SimpleUI` | `print()`, `get_input()` | **THIS EXAMPLE** — CLI, file logging, simple backends |
| **2** | `EventDrivenUI` | `print()`, `start_event_loop()` | Telegram, Discord, WhatsApp, HTTP API, WebSocket (callback/queue-based) |
| **3** | `BaseUI` | Nothing required — override what you change | Maximum flexibility, custom architectures |
| **4** | `UI` | — | Default terminal TUI (used when no custom UI is set) |

### Where a member lives

`AnyUI` carries only what belongs to the whole object — `append_to_output`, `run_async`, `is_local`, the `MultiUI` parent link — and one accessor per role. Every other member is reached *through* its role, so a caller asks `ui.display.append_to_output(...)` or `ui.input.ask_user(...)` rather than reading fifty methods off the UI to find the one it wants.

| Accessor | Contract | Answers for |
| --- | --- | --- |
| `ui.display` | `AnyUIDisplay` | output, answers, block markers, echo spans |
| `ui.input` | `AnyUIInput` | questions to the user, and the queue a typed message enters |
| `ui.picker` | `AnyUIPicker` | the structured choice widget |
| `ui.session` | `AnyUISession` | which conversation is open, which model answers, its meters |
| `ui.tools` | `AnyUITools` | a tool call's lifecycle and its approval state |

This changes nothing about the two methods you write below: `print()` and `get_input()` are `SimpleUI`'s own hooks, called by the message loop, and a caller holding `ui.input` or `ui.display` still lands on your override. A UI that renders one role and not another mixes in the matching inert default from `zrb.llm.presentation.ui.fallback` instead of implementing it.

## How It Works

The key idea: we **set our own UI factory** on the built-in `llm_chat` task and turn off its default terminal UI (`include_default_ui = False`). When the user runs `zrb llm chat`, it uses our UI instead of the default terminal one.

```python
import asyncio
import os

from zrb.builtin.llm.chat import llm_chat
from zrb.llm.presentation.ui import SimpleUI, create_ui_factory


class MinimalUI(SimpleUI):
    """The simplest possible UI - just implement print() and get_input()."""

    async def print(self, text: str, kind: str = "text") -> None:
        # Display output to the user. MUST be async — SimpleUI schedules it
        # via asyncio.create_task().
        print(text, end="", flush=True)

    async def get_input(self, prompt: str) -> str:
        if prompt:
            print(prompt, end="", flush=True)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, input, "You> ")


# create_ui_factory wires the factory parameters for you — one line.
llm_chat.ui_factories = [create_ui_factory(MinimalUI)]
# Replace the default terminal UI instead of running alongside it.
llm_chat.include_default_ui = False

# User runs: zrb llm chat
```

`create_ui_factory(MinimalUI, **kwargs)` forwards any extra keyword arguments to your `MinimalUI.__init__`, so you can pass configuration (a log file path, a client handle, etc.) without writing a factory function by hand.

## Required Methods

When extending `SimpleUI`, you implement just these 2 methods:

| Method | Purpose | Signature |
|--------|---------|-----------|
| `print` | Render output to the user | `async def print(self, text: str, kind: str = "text") -> None` |
| `get_input` | Get user input | `async def get_input(self, prompt: str) -> str` |

> Both methods are **async**. `SimpleUI` drives output through
> `asyncio.create_task()`, so `print()` must be a coroutine even if your body is
> synchronous.

## Quick Start

```bash
# Run the built-in chat command with the minimal UI
cd examples/chat-minimal-ui
zrb llm chat

# With an initial message
zrb llm chat --message "Hello, how are you?"

# With session persistence
zrb llm chat --session "my-conversation"

# With logging to a file (this example reads ZRB_CHAT_LOG_FILE)
ZRB_CHAT_LOG_FILE=chat.log zrb llm chat
```

## Going Further

- **Event-driven backends** (Telegram, Discord) — extend `EventDrivenUI` and implement `start_event_loop()`. See [`examples/chat-telegram/`](../chat-telegram/).
- **HTTP/streaming backends** (HTTP, SSE) — also extend `EventDrivenUI`; drive `handle_incoming_message()` from your request handler instead of a bot callback. See [`examples/chat-sse/`](../chat-sse/) and `zrb.runner.chat.http_ui.create_http_ui_factory` for the built-in example.
- **Dual mode** (CLI *and* an external channel) — keep `include_default_ui` at its default (`True`) and add your factory with `llm_chat.append_ui_factory(...)`; the terminal UI and yours then share one session.

## Related Files

- `src/zrb/llm/presentation/ui/__init__.py` — UI package docstring with the full class hierarchy
- `src/zrb/llm/presentation/ui/simple_ui_base.py` — `SimpleUI` base class
- `src/zrb/llm/presentation/ui/base/ui.py` — `BaseUI` (advanced) base class
- `src/zrb/llm/presentation/ui/default/ui.py` — default terminal UI (full TUI)
- `src/zrb/llm/presentation/ui/ui_factory.py` — `create_ui_factory` and friends
- `examples/chat-telegram/zrb_init.py` — event-driven multi-channel example
