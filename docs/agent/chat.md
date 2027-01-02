🔖 [Documentation Home](../README.md) > [Agent](README.md) > Chat

# Chat: Using `zrb llm chat`

How to work with the built-in coding agent in your terminal: starting it, the flags and slash commands, the modes that decide what it may do, and the keys that manage your messages. Read it as the user manual for the chat. To change what the agent is or does, use [Programming the Agent](llm-tasks.md) and the pages linked from [the section index](README.md).

## Table of Contents

- [How do I start a chat?](#how-do-i-start-a-chat)
- [CLI flags](#cli-flags)
- [TUI commands](#tui-commands)
- [Modes: what may the agent do without asking?](#modes-what-may-the-agent-do-without-asking)
- [Which shell commands run without asking?](#which-shell-commands-run-without-asking)
- [Attach files, images and screenshots](#attach-files-images-and-screenshots)
- [Recall and queue messages](#recall-and-queue-messages)
- [Ask a side question with `/btw`](#ask-a-side-question-with-btw)
- [Read back while a reply streams](#read-back-while-a-reply-streams)
- [Read the status bar](#read-the-status-bar)
- [Sessions, quiet chats and peer chats](#sessions-quiet-chats-and-peer-chats)
- [Voice and photo](#voice-and-photo)
- [Related](#related)

## How do I start a chat?

```bash
zrb llm chat "Can you help me refactor the user authentication service?"
```

This opens a full-screen chat where the assistant can read your code, run commands and carry out multi-step tasks, asking before it does anything risky. Without a message, `zrb llm chat` opens and waits.

- **Pipe a prompt.** `echo "explain this" | zrb llm chat`. Without a TTY, `--interactive` defaults to `false`: zrb prints the answer and exits.
- **Resume.** `zrb llm chat --session my-work` loads a saved conversation.
- **First time?** [Your First Chat](../get-started/first-chat.md) walks through setup and a first session.

## CLI flags

Every flag overrides the matching `ZRB_LLM_*` setting for this run only. An empty flag keeps your configured default.

| Flag | Values (default) | Purpose |
| --- | --- | --- |
| `--message` | string (or positional, or stdin) | Initial prompt to send on startup |
| `--model` | `provider:model` | Override `ZRB_LLM_MODEL` ([Models](models.md)) |
| `--session` | name | Resume or name a saved conversation, like `/load` |
| `--yolo` | `true`/`false`, or tool names (`Write,Edit`) | Auto-approve all tools or a subset |
| `--attach` | comma-separated paths | Attach images, PDFs, audio or other files to the first message |
| `--interactive` | `true`/`false` (`true` on a TTY) | Run the TUI, or one non-interactive turn |
| `--sandbox` | `true`/`false` | Turn filesystem [sandbox](sandbox.md) containment on or off |
| `--voice` | `off`, `speak`, `turns`, `conversation` | Apply a [voice preset](voice-and-camera.md) |
| `--volume` | `0`–`200` | Speech volume percentage (`ZRB_LLM_SPEECH_VOLUME`) |
| `--thinking` | `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `true`, `false` | Reasoning effort (`ZRB_LLM_THINKING`) |
| `--profile` | `minimal`, `standard`, `capable`, `auto` | System prompt profile (`ZRB_LLM_PROFILE`, see [Prompts](prompts.md#rung-7--file-backed-sections-and-profiles)) |
| `--memory` | `true`/`false` | Persistent [memory](context-and-memory.md#how-does-long-term-memory-work) (`ZRB_LLM_MEMORY_ENABLED`) |
| `--finish-nudge` | `true`/`false` | The turn-completion judge (`ZRB_LLM_FINISH_NUDGE_ENABLED`) |
| `--judge` | `on`, `off`, `auto-approve` | The [shell command judge](../configuration/llm-tools.md#shell-command-judge). `auto-approve` also auto-approves `safe` verdicts |

## TUI commands

Type `/info` or `/help` for the list in your build. The tokens that trigger each command are configurable: see [Slash Command Aliases](../configuration/llm-tui.md#slash-command-aliases). Any `/command` that matches a loaded [skill](skills.md) runs that skill.

### Conversation

| Command | Does |
| --- | --- |
| `/q`, `:q`, `/bye`, `/quit`, `/exit` | Exit |
| `/model <name>` | Switch the model, for example `/model openai:gpt-4o` |
| `/set <name> <value>` | Change a setting for the rest of the process, for example `/set LLM_SHOW_TOOL_CALL_RESULT_ENABLED on`. Any `CFG` field settable from Python works (name without the `ZRB_` prefix, case-insensitive). Tab completes names and values. `/set model`, `/set small_model` and `/set multimodal_model` switch that model live. Nothing is written to disk |
| `/save <name>` | Copy the conversation to `<name>` and continue in the copy. Messages other sessions sent to the old name are forwarded |
| `/load <name>`, `/resume <name>` | Load a named session, and re-register its saved sub-agent transcripts as idle sessions you can message |
| `/clear`, `/new` | Start an empty session without leaving the chat. The previous one stays saved. Refused while the model is working |
| `/compress`, `/compact` | Summarize the conversation to free context |
| `/rewind [n\|sha]` | List or restore file and history [snapshots](context-and-memory.md#how-do-i-undo-what-the-agent-did) |
| `/usage [session\|today\|week\|all]` | Token spend, cache hits, cost, component breakdown, compaction, tool and memory statistics |
| `/goal` | Show the session's open goal: objective, `done_when`, round budget, status |
| `/todo` | Show the session's todo checklist |

### Input and output

| Command | Does |
| --- | --- |
| `/attach <path>` | Attach a file to the next message |
| `/photo [device]`, `/p` | Capture a camera photo and attach it |
| `/screenshot [display]`, `/ss` | Capture the screen and attach it ([Screenshot](voice-and-camera.md#screenshot)) |
| `>` or `/redirect` | Copy the last AI reply to the clipboard |
| `>` or `/redirect <path>` | Save the last AI reply to a file |
| `/copy` | Copy the full transcript to the clipboard |
| `/copy <path>` | Save the full transcript to a file |
| `!` or `/exec <command>` | Run a shell command |
| `/btw <question>` | Ask a [side question](#ask-a-side-question-with-btw) |

### Modes and safety

| Command | Does |
| --- | --- |
| `/plan` | Toggle [Plan Mode](permissions.md#plan-mode) (read-only discovery) |
| `/yolo`, `/yolo <tools>` | Toggle auto-approve, or auto-approve only the named tools (`/yolo Write,Edit`) |
| `/sandbox [on\|off]` | Toggle or set filesystem [sandbox](sandbox.md) containment for this session |
| `/judge [on\|off]` | Toggle the [shell command judge](../configuration/llm-tools.md#shell-command-judge) for this session (never enables auto-approve) |

### Voice

| Command | Does |
| --- | --- |
| `/voice`, `/v` | Record speech. A pause, or `/voice` again, stops it, and the transcript is submitted like typed text. Needs `zrb[voice]` |
| `/handsfree` | Switch hands-free input on or off: each utterance becomes a turn, or answers the pending approval |
| `/speech` | Switch reading replies aloud on or off |
| `/volume [n\|++\|--]` | Report or set speech volume (`0`–`200`, or step up and down) |

`/photo`, `/screenshot`, `/voice`, `/handsfree` and `/speech` are documented in [Voice and Camera](voice-and-camera.md).

Want a command of your own? A custom command is a slash command added in Python: see [LLMChatTask API Reference → Triggers & Custom Commands](llmchat-task-reference.md#triggers--custom-commands).

## Modes: what may the agent do without asking?

By default zrb asks before it runs most tools. Four switches change that:

| Mode | Behavior |
| --- | --- |
| **Normal** (YOLO off) | Tools ask for confirmation unless a tool policy auto-approves them. The built-in chat auto-approves `Read`, `LS`, `Glob` and `Grep` inside the current directory (or the worktree the session entered), `WebSearch`, `WebFetch` and safe shell commands |
| **YOLO** | Every tool is auto-approved. `Ctrl+Y` toggles it |
| **Selective YOLO** | Only the named tools are auto-approved (`/yolo Write,Edit`) |
| **Plan Mode** | Read-only discovery: reading, searching and web research work, while edits, shell commands and delegation are denied. `ExitPlanMode` always asks, even in YOLO |

- **`Shift+Tab` cycles the edit mode**: `normal`, `accept-edits`, `plan`, back to `normal` (plain `Tab` on Termux). The status bar shows the current mode as a badge.
- **A permission policy overrides YOLO.** Fine-grained `ALLOW`, `DENY` and `ASK` rules win: an `ASK` rule forces a prompt even in YOLO. See [Permission Policy](permissions.md).
- **Where approvals go** can be changed: [Customizing Tool Approval](approval.md) and [Custom UI and Approval Channels](custom-ui.md).

## Which shell commands run without asking?

The `Shell` tool auto-approves known-safe, read-only commands without YOLO:

- **The list.** `ls`, `cat`, `grep`, `printenv` and similar. Bare `env` is excluded, because `env FOO=1 rm -rf x` runs arbitrary commands.
- **Metacharacters always ask.** A command carrying `>`, `|`, `;`, `&`, `` ` ``, `$()`, `<()`, `=()`, or a newline or carriage return goes to the prompt.
- **POSIX shells only.** The list speaks for `sh`, `bash`, `zsh`, `dash`, `ash` and `ksh`. A call naming another runtime (`ruby`, `php`, `node`, `pwsh`) reads the same text as code, so it always asks.
- **No git command is on the list**, not even `git status`. A repository's own `core.fsmonitor`, `diff.external` or textconv configuration makes git run a program of its choosing, with no flag to inspect, so git goes to the prompt (or the judge).
- **Flags that run a program or write a file send a listed command to the prompt**: `rg --pre`, `--pre-glob`, `--hostname-bin`; `sort -o`, `--output`, `--compress-program`; `uniq INPUT OUTPUT` (the second file is written); `file -C`, `--compile`. Abbreviated long options (`sort --out=out.txt`) count, and so does an argument for these commands that begins with `$` or `{`, because the shell could expand it into one of those flags after the check. The same commands without those flags stay auto-approved.

## Attach files, images and screenshots

- **`/attach <path>`** attaches a file to the next message. It is capped by `LLM_MAX_ATTACHMENT_BYTES` (20 MB by default), and the content is sniffed against its extension.
- **`--attach a.png,b.pdf`** attaches to the initial message.
- **Paste file paths.** A message that is only file paths attaches them the same way: iTerm2's "Save to Temp File and Paste Path" for a clipboard image, or files dragged into the terminal. Text files (`.md`, `.txt`, `.csv`, `.html`) stay pasted as text.
- **`/photo` and `/screenshot`** capture from the camera or the screen.

A model that cannot take images gets a description from `ZRB_LLM_MULTIMODAL_MODEL` ([Models](models.md#model-capabilities)).

## Recall and queue messages

### Recall what you typed

With nothing queued, `↑` in the input box walks back through messages you sent before, newest first: the user messages of the loaded conversation, then every message you have submitted in any session. `↓` walks forward and finally restores what you were typing. The cross-session list lives in `ZRB_LLM_PREVIOUS_MESSAGE_HISTORY_DIR` (default `~/.zrb/llm-previous-message-history/`), capped by `ZRB_LLM_PREVIOUS_MESSAGE_HISTORY_MAX_ENTRIES` (1000; `0` keeps all). Writing it is best-effort, so an unwritable directory never breaks a turn.

### Queue messages while the assistant works

A submitted message joins a queue and runs when the turn ahead finishes. A correction typed mid-turn stays in the queue where you can still edit or drop it. Once it is neither being edited nor younger than one second, the running turn takes it at its next model request, so the instruction is read inside that turn, not after it. The queue is listed above the input box, oldest first, with the recalled one marked `▸`:

```text
 📥 2 queued · ↑ edit · Ctrl+X drop · Ctrl+G send now
  1. fix the parser bug
 ▸2. and run the tests
```

| Key | What it does |
| --- | --- |
| `↑` | Recall the newest queued message into the input box; again for older ones |
| `↓` | Walk back toward the newest, then restore what you were typing |
| `Enter` | Replace the queued message with the edited text, in place |
| `Ctrl+X` | Drop the recalled message: it leaves the queue and its echo is removed from every transcript. The input returns to your pre-recall draft |
| `Ctrl+G` | Send all queued messages into the running turn now, skipping both waits |

- **Two messages are held back.** The one you are editing (after `↑`) and one younger than a second, so a typo can still be caught. `Ctrl+G` ignores both, because it is you asking.
- **A delivered message** leaves the panel, and its echo marker changes from `⏳` to `⏩` in every transcript. The whole message stays readable in the transcript; the panel repeats only its first line.
- **Multi-line paste** in a terminal without bracketed paste arrives as one submit per Enter. Lines submitted within `ZRB_LLM_UI_PASTE_MERGE_WINDOW` (100 ms) of a still-queued message are appended to it, so the model reads one message instead of a turn per line.
- **`Ctrl+X` in a `MultiUI`** (the terminal plus a Telegram bot, say): the queue entry is shared but each UI keeps its own echo, so all of them lose the line. If the turn already started while you had it recalled, it keeps running and only the recall is dropped.
- **`Ctrl+G` is not a submit.** What you are typing stays in the input box.

`Ctrl+G` prints one muted line saying what happened, for example `⏩ sent 2 queued message(s) into this turn (1 still waiting)`. The edge cases:

- **Waiting on your answer.** While an approval or question prompt is open, the queue waits with it (`⏩ waiting for your answer, so the queue runs after it`).
- **No live turn to hand off to.** A running turn is interrupted and the queue runs as its own turn (`⏩ interrupted the turn, so the queue runs next`). With nothing queued: `⏩ nothing was queued`.
- **The turn ends partway.** Messages already sent stay sent and the rest wait (`⏩ sent 1 queued message(s), then the run ended (1 still waiting)`).
- **Queued `/exec` jobs.** An `/exec` job is never handed to the model and keeps its order: only messages before it are sent. If one sits at the head, nothing is sent and the turn is interrupted so the queue runs first to last.

## Ask a side question with `/btw`

`/btw <question>` asks a separate agent that sees the conversation but has **no tools**: it cannot read a file or run a command, so it answers from what is already in context. It works while the assistant is thinking and does not disturb the running turn.

- **Where it appears.** A full-width panel above the input (twelve rows, scrolling), the same place a question or the sub-agent picker appears. It does not enter the transcript or the saved history.
- **Typing under the panel** starts a message in the input, and `Backspace`, `Delete` and the arrows edit it as usual.
- **Closing it.** `Enter` closes the panel and leaves the draft unsent, wherever the focus was, except over a prompt waiting for an answer, which is answered first. `Esc` also closes it. A second `/btw` replaces the answer.

## Read back while a reply streams

The transcript follows the newest line until you scroll away from it with the wheel, `PageUp` or `↑`. Then it stays where you put it, so a reply can stream in while you read an earlier one.

- **The pill.** When new output lands below your view, the row under the transcript shows `↓ New output · Ctrl+End or click to jump`. It is not a timer: it stays for as long as you are away from the bottom with something unseen, and goes the moment you are back on the last line, by any route.
- **Jump.** `Ctrl+End` or a click on the pill takes you to the newest output and follows it again. `Ctrl+End` works only while the pill shows; otherwise it still moves to the end of your draft. Many terminals send no `Ctrl+End`; `PageDown` or the wheel gets you there too.
- **Sending a message** also puts you back on the bottom, because the reply you are waiting for arrives there.

## Read the status bar

- **Tokens.** After the first request the bar shows accumulated usage, for example `💸 1.5k in · 34 out`, plus cached tokens (`· 1.2k cached`) and the current context size (`· 🧠 3.4k ctx`) when the provider reports them.
- **Reset.** The counters reset on `/load`, since past sessions' spend is not kept in the bar. Each UI of a `MultiUI` keeps its own totals. There is no setting for this; it uses the theme's `FAINT` style.
- **Activity.** While the assistant works the bar shows how long (`⏳ zrb is working (1m 12s)`), and during a tool call that tool and its time (`🧰 Shell 8s`). `ZRB_LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED=off` hides both.
- **Mode badge** shows `normal`, `accept-edits`, `plan`, and so on.

For spend over time, use `/usage`.

## Sessions, quiet chats and peer chats

- **Sessions and history**: saving, loading, retention and search are in [Context and Memory](context-and-memory.md#how-do-sessions-and-history-work).
- **A quiet chat** that sits idle near its compaction threshold is compacted before the provider's cache lapses ([Compacting a quiet chat](../configuration/llm-context.md#compacting-a-quiet-chat)).
- **Two chats on one machine** can message each other: [Session Messaging](session-messaging.md).

## Voice and photo

How `/photo`, `/voice`, `/handsfree` and `/speech` work and are configured is in [Voice and Camera](voice-and-camera.md). They depend on OS-level microphone and camera access, so failures are usually platform setup, not a zrb bug. Symptom-by-symptom fixes for macOS, Linux, Windows, WSL and Termux are in [Voice & Photo Troubleshooting](voice-troubleshooting.md).

## Related

- [Your First Chat](../get-started/first-chat.md): the tutorial for a first session
- [Programming the Agent](llm-tasks.md): the same agent from Python, as `LLMTask` and `LLMChatTask`
- [Permission Policy](permissions.md), [Sandbox](sandbox.md) and [Customizing Tool Approval](approval.md): control what the agent may do
- [Context and Memory](context-and-memory.md): compaction, sessions, memory and `/rewind`
- [Models](models.md): `--model`, `/model` and gateways
- [Voice and Camera](voice-and-camera.md) and [Voice & Photo Troubleshooting](voice-troubleshooting.md)
- [Session Messaging](session-messaging.md): chats that message each other
- [Chat TUI configuration](../configuration/llm-tui.md): aliases, colors and themes
- [Choosing Between Agent Harnesses](harness-comparison.md): when zrb is the right tool
- [LLM Chat Request Lifecycle](../architecture/chat-request-tour.md): what happens after you press Enter
- [Programming the Prompt](prompts.md): change the persona and rules behind the chat
- [LLMChatTask API Reference](llmchat-task-reference.md): custom commands, triggers and UI configuration for a chat you build
- [LSP](lsp.md): code intelligence by symbol name
- [LLM timeouts and limits](../configuration/llm-limits.md): timeouts, intervals and size caps
- [Built-in tasks](../tasks/builtin-tasks.md): the ready-made tasks zrb ships

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Chat
