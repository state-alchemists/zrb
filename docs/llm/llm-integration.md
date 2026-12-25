🔖 [Documentation Home](../README.md) > [LLM](./) > LLM Integration

# LLM Integration (AI Assistant)

Zrb comes with a built-in AI assistant that can read your codebase, perform actions on your behalf, and carry out multi-step software engineering tasks.

This page covers the end-user surface: the interactive TUI and embedding `LLMTask`/`LLMChatTask` in your own project. To register custom tools, delegate to sub-agents, override model capabilities, or tune context management, see [Extending the LLM](extending-the-llm.md). Deciding between zrb and a standalone coding agent (Claude Code, opencode, DeepSeek Harness, Pi)? See [Choosing Between Agent Harnesses](harness-comparison.md).

---

## Table of Contents

- [Interactive Chat](#interactive-chat-zrb-llm-chat)
  - [CLI Flags](#cli-flags)
  - [TUI Commands](#tui-commands)
  - [Recalling Previous Messages](#recalling-previous-messages)
  - [Queued Messages](#queued-messages)
  - [Session Token Tracking](#session-token-tracking)
  - [Quiet Chats and Peer Sessions](#quiet-chats-and-peer-sessions)
  - [Approval Policies](#approval-policies)
  - [Troubleshooting: Voice & Photo](#troubleshooting-voice--photo)
- [Permission Policy System](./permission-policy.md)
- [Sandbox (Filesystem Containment)](./sandbox.md)
- [Plan Mode](./plan-mode.md)
- [Session Messaging](./session-messaging.md)
- [Programmatic Usage](#programmatic-usage-llmtask-and-llmchattask)
- [Quick Reference](#quick-reference)
- [Extending the LLM](extending-the-llm.md) — built-in tools, custom tools, sub-agents, model capabilities, context management

---

## Interactive Chat (`zrb llm chat`)

The primary way to interact with the AI assistant is through the terminal user interface (TUI).

```bash
zrb llm chat "Can you help me refactor the user authentication service?"
```

This launches a full-screen chat application where you can have a conversation with the assistant. You can also pipe a prompt over stdin (`echo "explain this" | zrb llm chat`); without a TTY, `--interactive` defaults to `false` and zrb prints the answer and exits.

### CLI Flags

Every flag below overrides the matching `ZRB_LLM_*` environment setting for this run only; leaving a flag empty keeps your configured default.

| Flag | Values / Default | Purpose |
|------|------------------|---------|
| `--message` | string (or positional / stdin) | Initial prompt to send on startup |
| `--model` | provider:model string | Override `ZRB_LLM_MODEL` for this session |
| `--session` | session name | Resume or name a saved conversation (like `/load`) |
| `--yolo` | `true`/`false`, or comma-separated tool names (e.g. `Write,Edit`) | Auto-approve all tools or a selected subset |
| `--attach` | comma-separated file paths | Attach images, PDFs, audio, or other files to the initial message |
| `--interactive` | `true`/`false` (default: `true` on a TTY) | Run the interactive TUI or a single non-interactive turn |
| `--sandbox` | `true`/`false` | Enable or disable filesystem [sandbox](./sandbox.md) containment |
| `--voice` | `off` \| `speak` \| `turns` \| `conversation` | Apply a [voice preset](voice-camera.md) for speech and dictation |
| `--volume` | `0`–`200` | Override speech playback volume percentage (`ZRB_LLM_SPEECH_VOLUME`) |
| `--thinking` | `minimal` \| `low` \| `medium` \| `high` \| `xhigh` \| `max` \| `true` \| `false` | Override model reasoning effort (`ZRB_LLM_THINKING`) |
| `--profile` | `minimal` \| `standard` \| `capable` \| `auto` | Override the system prompt profile (`ZRB_LLM_PROFILE`) |
| `--memory` | `true`/`false` | Enable or disable persistent [memory](../technical-specs/llm-memory.md) (`ZRB_LLM_MEMORY_ENABLED`) |
| `--finish-nudge` | `true`/`false` | Enable or disable the turn-completion judge (`ZRB_LLM_FINISH_NUDGE_ENABLED`) |
| `--judge` | `on` \| `off` \| `auto-approve` | Control the [shell command judge](../configuration/llm-tools.md#shell-command-judge) (`auto-approve` also auto-approves `safe` verdicts) |

### TUI Commands

| Command | Description |
|---------|-------------|
| `/q`, `:q`, `/bye`, `/quit`, `/exit` | Exit the application |
| `/info`, `/help` | Show all available commands |
| `/compress`, `/compact` | Summarize conversation to free context |
| `/model <name>` | Switch LLM model (e.g., `/model openai:gpt-4o`) |
| `/set <name> <value>` | Change a setting for the rest of the process, e.g. `/set LLM_SHOW_TOOL_CALL_RESULT_ENABLED on`. Any `CFG` field settable from Python is accepted (name without the `ZRB_` prefix, case-insensitive); Tab completes names, and values with model names, `on`/`off`, or the current value. `/set model`, `/set small_model` and `/set multimodal_model` switch that model live, like `/model`. Nothing is written to disk |
| `/yolo` or `/yolo <tools>` | Toggle auto-execute mode. With tool names (e.g., `/yolo Write,Edit`), selectively auto-approve only those tools |
| `/load <name>`, `/resume <name>` | Load a named session, and re-register its saved sub-agent transcripts as idle sessions you can message |
| `/save <name>` | Copy the current conversation to `<name>` and continue in the copy; messages other sessions had sent to the old name are forwarded to the new one |
| `/clear`, `/new` | Start a new empty session without leaving the chat; the previous one stays saved (`/load` returns to it). Refused while the model is working |
| `/attach <file_path>` | Attach a file to next message (capped by `LLM_MAX_ATTACHMENT_BYTES`, default 20MB; content is sniffed against its extension). Pasting a message that is only file paths attaches them the same way — iTerm2's "Save to Temp File and Paste Path" for a clipboard image, or files dragged into the terminal. Text files (`.md`, `.txt`, `.csv`, `.html`) stay pasted as text |
| `/photo [device]`, `/p [device]` | Capture a photo from the camera and attach it to the next message (device is optional and tab-completes; auto-detected per platform) |
| `/screenshot [display]`, `/ss [display]` | Capture the screen and attach it to the next message (display is optional and tab-completes; see [Screenshot](voice-camera.md#screenshot)) |
| `>` or `/redirect` (bare) | Copy last AI response to clipboard |
| `>` or `/redirect <file_path>` | Save last AI response to a file |
| `/copy` (bare) | Copy full conversation transcript to clipboard |
| `/copy <file_path>` | Save full conversation transcript to file |
| `!` or `/exec <shell_cmd>` | Execute shell command |
| `/btw <question>` | Ask a side question answered by a separate agent that sees the conversation but has **no tools** — it cannot read a file or run a command, so it answers from what is already in context. The exchange is not saved to history, and it is shown in a panel above the input (`Enter` closes it without submitting the draft; `Esc` also closes it) rather than scrolled into the transcript. Works while the assistant is thinking |
| `/plan` | Toggle [Plan Mode](./plan-mode.md) (read-only discovery) |
| `/sandbox [on\|off]` | Toggle or set filesystem [sandbox](./sandbox.md) containment for the current session without changing deployment config |
| `/judge [on\|off]` | Toggle or set the [shell command judge](../configuration/llm-tools.md#shell-command-judge) consultation for the current session (never enables auto-approve) |
| `/usage [session\|today\|week\|all]` | Show token spend, prompt-cache hits, cost (when priced), component breakdown, compaction summary, tool stats, and memory stats |
| `/goal` | Display the session's open goal (objective, `done_when` condition, round budget, and status) in the panel above the input |
| `/todo` | Display the session's todo checklist in the panel above the input |
| `/rewind [n\|sha]` | List or restore filesystem + history [snapshots](../configuration/llm-context.md#rewind--snapshots) (on by default; `ZRB_LLM_REWIND_ENABLED`) |
| `/voice`, `/v` | Record speech: a pause or `/voice` again stops, and the transcript is submitted like typed text — it queues for the next turn (or answers a prompt already on screen). Needs `zrb[voice]` |
| `/handsfree` | Switch hands-free voice input on or off: every utterance becomes a turn, or answers the pending approval |
| `/speech` | Switch reading replies aloud on or off |
| `/volume [n\|++\|--]` | Report or adjust speech volume (`0`–`200`, or step up/down with `+`/`-`) |

> 💡 **Tip:** Any `/command` that matches a loaded skill will be executed as a skill.
>
> The token(s) that trigger each command are configurable — see [Slash Command Aliases](../configuration/llm-tui.md#slash-command-aliases). `/photo`, `/screenshot`, `/voice`, `/handsfree` and `/speech` come from [Voice and camera](voice-camera.md) and are configured there.

A `/btw` answer arrives in a full-width panel docked above the input, the same place a question or the sub-agent picker appears: the question first, then the answer, at twelve rows that scroll instead of pushing the conversation away. Typing under the panel starts a message in the input, where `Backspace`, `Delete` and the arrow keys edit it as usual. `Enter` closes the panel and leaves the draft unsent, wherever the focus was — except over a prompt waiting for an answer, which is answered first; `Esc` also closes it, and a second `/btw` replaces its answer. Nothing from the exchange enters the transcript or the saved history, which is the point of asking on the side — and if the assistant is mid-turn when you ask, the answer does not disturb it.

### Recalling Previous Messages

With nothing queued, `↑` in the input box walks back through messages you sent before, newest first: the user messages of the conversation you loaded (`/load`, or `--session` at startup), then every message you have submitted in any session. `↓` walks forward and finally restores what you were typing.

The cross-session list is kept in `ZRB_LLM_PREVIOUS_MESSAGE_HISTORY_DIR` (default `~/.zrb/llm-previous-message-history/`), capped at `ZRB_LLM_PREVIOUS_MESSAGE_HISTORY_MAX_ENTRIES` (default 1000; `0` keeps all). Writing it is best-effort: an unwritable directory never breaks a turn.

### Queued Messages

A submitted message never goes straight into the model's context: it joins the queue and runs when the turn ahead of it finishes. That holds mid-turn too, so a correction typed while the assistant is thinking stays in the queue where you can still edit or drop it — and once it is neither being edited nor younger than one second, the running turn takes it at its next model request, so an instruction given mid-turn is read inside that turn rather than after it. What is waiting is listed above the input box, oldest first, with the one recalled for editing marked `▸`:

```text
 📥 2 queued · ↑ edit · Ctrl+X drop · Ctrl+G send now
  1. fix the parser bug
 ▸2. and run the tests
```

The panel names the three keys that act on the queue, so the accelerator is visible exactly when it matters. `Ctrl+G` skips both waits: it sends everything queued into the running turn at once.

| Key | What it does |
|-----|--------------|
| `↑` | Recall the newest queued message into the input box. Press it again to walk to older ones |
| `↓` | Walk back toward the newest, then restore whatever you were typing before the first recall |
| `Enter` | Replace the queued message with the edited text, in place — rather than submitting a new one |
| `Ctrl+X` | Drop the recalled message: it leaves the queue and its echoed line is taken out of every transcript. The input goes back to whatever you were typing before the recall |
| `Ctrl+G` | Send the queued messages into the running turn now, without waiting for the rest of the turn or for the grace window |

A message is delivered by the run itself at each clean boundary — the start of its next model request — with two exceptions. One is the message you are editing: while it sits in the input box after `↑`, it is held back, and the messages queued behind it still go; press `Enter` and it rejoins the queue at the next boundary. The other is a message younger than one second, so that a typo can still be caught with `↑` after `Enter`. `Ctrl+G` ignores both rules, because it is you asking.

The echoed `💬` line stays in the transcript above, so the whole of a queued message is always readable; the panel repeats only its first line. A multi-line paste in a terminal without bracketed paste arrives as one submit per Enter keystroke: lines submitted within `ZRB_LLM_UI_PASTE_MERGE_WINDOW` (default 100 ms) of a still-queued message are appended to it, so the model reads one message instead of a turn per line. The message loop holds a fresh keyboard submission for the rest of that window before it starts the turn, so an idle loop cannot take the first line up before the second arrives, and the window is measured from after the echo and the redraw, so a slow Markdown render cannot expire it in the middle of the paste.

`Ctrl+X` reaches every transcript. In a `MultiUI` — the terminal plus a Telegram bot, say — the queue entry is shared but each UI keeps its own echo, so all of them lose the line; if the message's turn started while you had it recalled, it is left running and only the recall is dropped. Either way the input goes back to your pre-recall draft, so a recalled message you dropped cannot be sent again by a later `Enter`.

`Ctrl+G` flushes the queue into the turn that is running now instead of waiting for it to finish, and one muted line under the transcript says which of four things happened:

```text
 ⏩ sent 2 queued message(s) into this turn (1 still waiting)
```

The queued messages are handed to the live turn when there is one, so the model reads them at its next request.

When a turn cannot accept them directly, `Ctrl+G` handles each edge case explicitly:

- **Waiting on your answer:** While an approval or question prompt is open, the queue waits with it (`⏩ waiting for your answer, so the queue runs after it`).
- **No live turn to hand off to:** A running turn is interrupted and the queue runs as its own turn right after (`⏩ interrupted the turn, so the queue runs next`). With nothing queued, the key prints `⏩ nothing was queued`.
- **Turn ends partway through:** Messages already sent stay sent and the rest wait (`⏩ sent 1 queued message(s), then the run ended (1 still waiting)`, or `… — interrupted the turn so the rest run next` when a remaining turn was interrupted).
- **Queued `/exec` jobs:** An `/exec` job is never handed to the model and preserves order — only messages *before* it are sent. If an `/exec` job sits at the head, nothing is sent and the turn is interrupted so the queue runs first to last.

`Ctrl+G` is not a submit: what you are typing stays in the input box for you to edit or send with `Enter`.

A delivered message leaves the panel, and its echo line changes marker from `⏳` to `⏩` in every transcript, so what the model actually read stays on screen while what is still waiting stays in the list.

### Session Token Tracking

The TUI status bar tracks accumulated LLM token usage across all requests in a session. After the first LLM request completes, the status bar displays a token count like:

```
💸 1.5k in · 34 out
```

When the provider reports them, cached input tokens (`· 1.2k cached`) and the current context size (`· 🧠 3.4k ctx`) are appended.

The counters reset whenever you switch conversations via `/load`, since past sessions' spend is not persisted. Tokens are tracked per-UI instance — in a `MultiUI` setup each child UI maintains its own totals.

There are no configuration knobs for this feature; it always appears (non-zero after the first request) and uses the theme's `FAINT` style.

While the assistant is working, the status bar also shows how long it has been working (`⏳ zrb is working (1m 12s)`) and, while a tool call runs, that tool and its elapsed time (`🧰 Shell 8s`). `ZRB_LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED=off` hides both.

### Quiet Chats and Peer Sessions

A chat that sits idle near its compaction threshold is compacted before the provider's cache lapses; see [Compacting a quiet chat](../configuration/llm-context.md#compacting-a-quiet-chat).

Two chats open on one machine can message each other; see [Session Messaging](session-messaging.md).

### Approval Policies

By default, Zrb prompts for confirmation before executing most tools. This is controlled by YOLO mode and the [Permission Policy](./permission-policy.md) system:

| Mode | Behavior |
|------|----------|
| **YOLO off** | Tools require confirmation unless a tool policy auto-approves them (the built-in chat auto-approves, e.g., `Read`/`LS`/`Glob`/`Grep` inside the current directory or the worktree the session entered, `WebSearch`/`WebFetch`, and safe shell commands) |
| **YOLO on** | All tools auto-approved |
| **Selective YOLO** | Only specified tools auto-approved (e.g., `/yolo Write,Edit`) |
| **Permission Policy** | Fine-grained `ALLOW`/`DENY`/`ASK` rules that can override YOLO |
| **Plan Mode** | Strict read-only mode for discovery. See [Plan Mode](./plan-mode.md) |

**Safe Command Policy:** The `Shell` tool automatically approves known-safe read-only commands (e.g., `ls`, `cat`, `grep`) without requiring YOLO mode. Commands with dangerous shell metacharacters (`>`, `|`, `;`, `&`, `` ` ``, `$()`, `<()`, `=()`, `\n`, `\r`) always require explicit approval. The list only speaks for POSIX shells (`sh`, `bash`, `zsh`, `dash`, `ash`, `ksh`): a call that names another runtime in `shell` (`ruby`, `php`, `node`, `pwsh`) reads the same text as code, so it always goes to the prompt. Known-safe prefixes include `ls`, `cat`, `grep`, `printenv`, and similar read-only commands — note that bare `env` is intentionally excluded as `env FOO=1 rm -rf x` can execute arbitrary commands. **No git command is on the list**, not even `git status` or `git diff`: a repository's own `core.fsmonitor`, `diff.external` or textconv configuration makes git run a program of its choosing with no flag to inspect, so git commands go to the approval prompt (or the judge) instead.

An allowlisted command stops being auto-approved, and goes to the normal approval prompt, when it carries a flag that runs a program or writes a file: `rg --pre` / `--pre-glob` / `--hostname-bin`, `sort -o` / `--output` / `--compress-program`, `uniq INPUT OUTPUT` (the second file is written), and `file -C` / `--compile`. Abbreviated long options (`sort --out=out.txt`) count as well, and so does an argument for these four commands that begins with `$` or `{`, because the shell could expand it into one of those flags after the check. The same commands without those flags (`rg pattern`, `sort file`, `uniq file`) stay auto-approved.

### Troubleshooting: Voice & Photo

How `/photo`, `/voice`, `/handsfree` and `/speech` work, and how to configure them, is in [Voice and Camera](voice-camera.md). They depend on OS-level microphone/camera access, so failures are usually platform setup, not a zrb bug. Symptom-by-symptom fixes (macOS/Linux/Windows/WSL/Termux, including building a WSL2 kernel with camera support) are in [Voice & Photo Troubleshooting](voice-photo-troubleshooting.md).

---

## Programmatic Usage (`LLMTask` and `LLMChatTask`)

You can also integrate the LLM directly into your automated workflows using two specialized task types. Both accept `message`, `system_prompt`, and `prompt_manager` as values, templates, callables, or sections — see the full guide at **[Programming the Prompt](programming-the-prompt.md)** for examples of each rung.

### `LLMTask` (Single-Shot)

Use `LLMTask` for single-shot requests where you need the LLM to process input and return a result. Each run is one turn; give it a fixed `conversation_name` and later runs continue that conversation.

```python
from zrb import LLMTask, StrInput, Tpl, cli

summarize_task = cli.add_task(
    LLMTask(
        name="summarize",
        system_prompt="You are an expert summarizer.",
        input=StrInput(name="text"),
        message=Tpl("Please summarize the following text: {ctx.input.text}")
    )
)
```

### `LLMChatTask` (Conversational)

Use `LLMChatTask` to create your own fully customizable, interactive chat interfaces.

```python
from zrb import LLMChatTask, Tpl, cli, StrInput
from zrb.llm.presentation.ui import UIConfig

custom_chat = cli.add_task(
    LLMChatTask(
        name="custom-chat",
        ui_config=UIConfig(greeting="Hello from your custom assistant!"),
        input=[StrInput(name="user_message", description="Your message")],
        message=Tpl("{ctx.input.user_message}")
    )
)
```

> 📖 **API Reference:** For the full `LLMChatTask` builder API — tools, guidance, hooks, policies, triggers, and custom commands — see the [LLMChatTask API Reference](../task-types/llmchat-task.md).

### Comparison

`LLMTask` is single-shot (one turn per run, history kept under its `conversation_name`) with no TUI; `LLMChatTask` is an interactive chat with a persistent session. Both take custom tools. Full feature matrix: [LLMChatTask API Reference → Comparison with LLMTask](../task-types/llmchat-task.md#comparison-with-llmtask).

---

## Quick Reference

| Command | Description |
|---------|-------------|
| `zrb llm chat` | Start interactive chat |
| `zrb llm chat "message"` | Start with initial message |

| Task Type | Import | Use Case |
|-----------|--------|----------|
| `LLMTask` | `from zrb import LLMTask` | Single processing |
| `LLMChatTask` | `from zrb import LLMChatTask` | Interactive chat |

---

🔖 [Documentation Home](../README.md) > [LLM](./) > LLM Integration
