🔖 [Documentation Home](../README.md) > [Configuration](README.md) > [LLM Configuration](llm-config.md) > Limits

# LLM Timeouts & Limits

Timeouts, polling intervals and size caps across the agent.

## Table of Contents

- [Timeout Configuration](#timeout-configuration)
- [Interval & Delay Configuration](#interval--delay-configuration)
- [Size & Limit Configuration](#size--limit-configuration)
- [`/usage` Resume Line](#usage-resume-line)
- [Related](#related)

---

## Timeout Configuration

Task-runtime timings that are not LLM-specific (readiness checks, the scheduler tick, process cleanup, web shutdown) are in [General Environment Variables → Task Runtime](env-vars.md#task-runtime).

Values are in **milliseconds** unless the row says otherwise.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_SSE_KEEPALIVE_TIMEOUT` | How long to wait before sending an SSE keepalive ping (ms) | `60000` |
| `ZRB_LLM_REQUEST_TIMEOUT` | Deadline for one model request, for every agent (main, sub-agent, programmatic). Catches a provider that accepts the connection then stops sending, which no retry detects. `0` disables. (ms) | `300000` |
| `ZRB_LLM_INPUT_QUEUE_TIMEOUT` | Polling interval for the chat input queue (ms) | `500` |
| `ZRB_LLM_SHELL_KILL_WAIT_TIMEOUT` | Time to wait for a shell process to exit after SIGTERM before SIGKILL (ms) | `5000` |
| `ZRB_LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS` | How long a command that outran its `Shell` timeout keeps running in the background before zrb kills it; `0` kills it at the timeout instead (**seconds**) | `1800` |
| `ZRB_LLM_BACKGROUND_WAIT_MAX` | Max time a single `GetDelegationResult`/`MonitorProcess` `wait=` call may block before returning "still running" (**seconds**, not ms). A wait the ceiling cuts short says how long it held and that the ceiling is why | `1800` |
| `ZRB_LLM_BACKGROUND_WAKE_ENABLED` | Whether a session is told when a background `Shell` command ends. A running turn reads it at its next model request; an idle session takes a turn of its own. `off` leaves the exit to the next turn's live context | `on` |
| `ZRB_LLM_BACKGROUND_WAKE_MAX_CONSECUTIVE` | How many wake-ups may reach a session in a row with no message from the user in between; later ones wait for the next turn's live context. `0` removes the limit | `5` |
| `ZRB_LLM_SESSION_MESSAGE_ENABLED` | Whether separate chat sessions on this machine can message each other: the main agent gets `ListSessions` and `SendMessageToSession`, and a terminal chat reads its inbox every `ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL` ms (2 s by default). A running turn reads a message at its next model request; an idle session takes a turn of its own. `off` removes the tools and stops reading; messages already sent wait. See [ADR-0183](../adr/adr-0183.md) | `on` |
| `ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL` | How often a terminal chat looks in its session inbox and refreshes its presence record (ms); a message can wait this long before the chat sees it. Floored at `500` and capped at `10000`, so the presence record stays live. The reader does not run while `ZRB_LLM_SESSION_MESSAGE_ENABLED` is `off`. Low-power default `5000`. | `2000` |
| `ZRB_LLM_SESSION_MESSAGE_MAX_CONSECUTIVE` | How many messages from other sessions may reach a session in a row with no message from the user in between; later ones wait in the inbox until the user writes, so two sessions cannot answer each other forever. `0` removes the limit | `5` |
| `ZRB_LLM_WEB_PAGE_TIMEOUT` | Playwright page load timeout (ms) | `30000` |
| `ZRB_LLM_WEB_HTTP_TIMEOUT` | HTTP request timeout for web tools and search (ms) | `30000` |
| `ZRB_LLM_MODEL_FETCH_TIMEOUT` | Timeout for fetching Ollama model list (ms) | `5000` |
| `ZRB_LLM_GIT_CMD_TIMEOUT` | Timeout for the git commands that build live/system context — branch, status, log, and the is-a-git-dir probe (ms). Does not apply to agent-invoked git work (snapshots, worktrees). | `5000` |

## Interval & Delay Configuration

All interval and delay values are in **milliseconds**.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_UI_STATUS_INTERVAL` | Polling interval for the TUI status loop (ms) | `1000` |
| `ZRB_LLM_UI_LONG_STATUS_INTERVAL` | Interval for updating slow-changing info (CWD, git branch) in TUI (ms) | `60000` |
| `ZRB_LLM_UI_REFRESH_INTERVAL` | Idle repaint interval of the TUI output pane (ms) | `3000` |
| `ZRB_LLM_UI_LOW_POWER_ENABLED` | Preset for a slow machine, or a chat left open beside another busy terminal program (Claude Code in the next pane, say). While `on`, each setting below that you have not set yourself takes a low-cost value: `ZRB_LLM_UI_ACTIVE_REFRESH_INTERVAL` `1000`, `ZRB_LLM_UI_MIN_REDRAW_INTERVAL` `500`, `ZRB_LLM_UI_TRANSCRIPT_MAX_CHARS` `200000`, `ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL` `5000` and `ZRB_LLM_UI_MOUSE_SUPPORT_ENABLED` `off`. A setting you set on its own always wins. | `off` |
| `ZRB_LLM_UI_ACTIVE_REFRESH_INTERVAL` | Repaint interval of the TUI while a turn runs or a confirmation waits (ms). It also paces the working dots: one step per repaint. Floored at `100`. Idle repaints use `ZRB_LLM_UI_REFRESH_INTERVAL`. Low-power default `1000`. | `500` |
| `ZRB_LLM_UI_MIN_REDRAW_INTERVAL` | Shortest gap between two repaints caused by streamed output (ms). Lower is smoother, higher leaves the CPU and the terminal quieter; only the transcript waits, typing and panels repaint at once. Low-power default `500`. | `300` |
| `ZRB_LLM_UI_TRANSCRIPT_MAX_CHARS` | Longest the transcript pane grows (characters). Past it the oldest half leaves the pane, one line says so, and `/load` reads the conversation again from history. Each streamed chunk re-sets the pane's text, so a smaller cap makes each repaint cheaper. Floored at `10000`. Low-power default `200000`. | `500000` |
| `ZRB_LLM_UI_FLUSH_INTERVAL` | How often buffered output is flushed to event-driven UIs (ms) | `500` |
| `ZRB_LLM_UI_PASTE_MERGE_WINDOW` | Merge messages submitted within this many ms of the previous one into one — so a multi-line paste in a terminal without bracketed paste does not become one LLM turn per line. `0` disables. | `100` |
| `ZRB_LLM_UI_MOUSE_SUPPORT_ENABLED` | Let the full-screen chat read the mouse (wheel scrolling, clicks, drag selection in its panes). While `on` the terminal's own scrolling and text selection do not work inside zrb (iTerm2: hold Option to select); `off` gives them back. zrb asks the terminal for motion only while a button is held, not for every hover. `off` under `ZRB_LLM_UI_LOW_POWER_ENABLED`. | `on` |
| `ZRB_LLM_UI_SYNCHRONIZED_OUTPUT_ENABLED` | Draw each frame of the full-screen chat in one piece, bracketed in synchronized output (terminal mode 2026), so a terminal showing zrb beside another busy program (Claude Code in the next pane, say) does not show half-drawn frames. A terminal that does not know the mode ignores it; turn it `off` only if yours misbehaves. | `on` |

## Size & Limit Configuration

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_MAX_COMPLETION_FILES` | Maximum files listed for `@path` autocompletion. Inside a git repository the list is what git tracks plus untracked files that `.gitignore` does not exclude, so ignored build output does not count; elsewhere the directory is walked. Past the cap, completion falls back to plain path prefixes instead of fuzzy matching. | `5000` |
| `ZRB_LLM_MAX_OUTPUT_CHARS` | Maximum characters returned by shell command and file read tools | `100000` |
| `ZRB_LLM_MAX_CONSOLE_OUTPUT_CHARS` | Max characters of a shell command's output mirrored to the console (separate from `ZRB_LLM_MAX_OUTPUT_CHARS`, which caps what the model sees). Output past the cap is still captured and reaches the model. | `100000` |
| `ZRB_LLM_MAX_TOOL_RESULT_CHARS` | Model-facing tool-result threshold (characters). With `ZRB_LLM_TOOL_SPILL_ENABLED=on`, larger results are spilled losslessly to a private local store and replaced by a preview and a `ReadToolResult` handle; otherwise they are flagged `oversized` in app-only metadata and passed through. `0` disables both. | `100000` |
| `ZRB_LLM_TOOL_SPILL_ENABLED` | Enables lossless spill above `ZRB_LLM_MAX_TOOL_RESULT_CHARS`. The payload is stored under the system temp directory; `ReadToolResult` pages it or filters by literal substring. | `off` |
| `ZRB_LLM_HISTORY_MAX_DISPLAY_CHARS` | Default `max_length` (characters) when formatting/replaying conversation history via `format_history_as_text` in `history_formatter.py` (ignored when `full=True`) | `5000` |
| `ZRB_LLM_HISTORY_TRUNCATE_LENGTH` | Maximum chars per field when formatting history entries | `100` |
| `ZRB_LLM_MAX_IMAGE_DIMENSION` | Longest-edge cap (pixels) for attached images before sending to LLM | `1568` |
| `ZRB_LLM_IMAGE_JPEG_QUALITY` | JPEG quality (1-95) for re-encoding photos; PNGs are unaffected | `85` |
| `ZRB_LLM_MAX_ATTACHMENT_BYTES` | Maximum file size (bytes) accepted by `/attach` and the other attachment paths (web chat upload, chat-telegram example) — checked before the file is read. `0` or negative disables the cap. | `20000000` |
| `ZRB_LLM_READ_IMAGE_ENABLED` | When on, `Read` on a PNG, JPEG, GIF or WebP file attaches the image for the model to see — scaled like `/attach`, capped by `ZRB_LLM_MAX_ATTACHMENT_BYTES`, and described by `ZRB_LLM_MULTIMODAL_MODEL` for a text-only model. Off, `Read` refuses image files. | `on` |
| `ZRB_LLM_UI_MAX_BUFFER_SIZE` | Maximum buffered output chars before a forced flush (event-driven UIs) | `2000` |
| `ZRB_LLM_MAX_SKILLS_IN_CATALOG` | Skills listed in the prompt's skill catalogue before truncating with a pointer to `SearchSkill` (which always reaches the rest) — a token-economy cap. `0` or negative lists all. | `10` |
| `ZRB_LLM_MAX_AGENTS_IN_ROSTER` | Sub-agents listed in the delegation tools' AVAILABLE AGENTS roster before truncating with a pointer to `SearchAgent` (which always reaches the rest) — a token-economy cap. `0` or negative lists all. | `10` |
| `ZRB_LLM_MAX_PARALLEL_DELEGATIONS` | Max sub-agent tasks one `DelegateToAgent` fan-out (`tasks=[...]`) runs at once. Each is its own LLM run on the shared rate limiter (and, with `isolate_worktree`, its own git worktree). Paces concurrency, not total: a 50-task call still runs all 50, at most N in flight. `0` or negative disables. | `10` |

> 💡 `ZRB_LLM_MAX_IMAGE_DIMENSION` and `ZRB_LLM_IMAGE_JPEG_QUALITY` also apply to `/photo` captures (see [Voice and Camera → Camera](llm-voice-camera.md#camera)), which are downscaled and re-encoded like pasted or attached images.

## `/usage` Resume Line

`/usage` reads the local log, so every number it prints describes a turn already paid for — except one line, and this is the pair that decides when it appears. It warns when the conversation's saved history is large and its newest message is old. Past a provider's prompt-cache lifetime the prefix is re-sent whole as fresh input, costing roughly as many uncached tokens as the history holds; opening a new session pays only its own system prompt (typically 18–24k tokens).

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_UI_USAGE_RESUME_GAP_SECONDS` | How long the conversation must have been idle, measured from the newest message in its saved history, before `/usage` adds the line. `1200` (20 minutes) is four times the five-minute lifetime a prompt cache has by default, so an ordinary pause stays quiet. `0` or negative turns the line off. | `1200` |
| `ZRB_LLM_UI_USAGE_RESUME_HISTORY_TOKENS` | How large the history must be, in tokens, for the line to appear. Below it, picking the thread back up costs little more than opening a new session. `0` or negative turns the line off. | `100000` |

The estimate is an upper bound: it charges the whole history, so a provider still holding part of the prefix cached makes resuming cheaper than the line says.

## Related

- [Tools](../agent/tools.md): the tools these timeouts and caps apply to
- [Chat](../agent/chat.md): the session the intervals and delays belong to
- [LLM Models, Providers & Rate Limits](llm-models.md): rate limits on model calls
- [LLM Configuration](llm-config.md): the other LLM settings pages
- [Session messaging](../agent/session-messaging.md): chats on one machine that message each other

---

🔖 [Documentation Home](../README.md) > [Configuration](README.md) > [LLM Configuration](llm-config.md) > Limits
