🔖 [Documentation Home](../README.md) > [Agent](README.md) > Hooks

# Hooks

Hooks run your code at fixed points in an agent's life: a session starts, a prompt is submitted, a tool is about to run, a turn ends. A hook can log, inject context, rewrite a tool's input, block a call, or ask the model to keep going. Use them to enforce policy, add context and automate side effects without changing zrb.

The system is **modeled on Claude Code hooks**: the same files, stdin payload, `CLAUDE_*` environment variables and matcher/decision JSON, so most single-hook Claude configurations work unchanged. It is not a full reimplementation; the multi-hook execution model in particular differs. Read [Differences from Claude Code](claude-compatibility.md#differences-from-claude-code) before porting a non-trivial hook.

## Table of Contents

- [Quick start](#quick-start)
- [Which hook should I write?](#which-hook-should-i-write)
- [Where hooks live](#where-hooks-live)
- [Events](#events)
- [The hook file format](#the-hook-file-format)
- [Hook types](#hook-types)
- [Matchers: when a hook runs](#matchers-when-a-hook-runs)
- [Priority and order](#priority-and-order)
- [Decisions: block, allow, rewrite](#decisions-block-allow-rewrite)
- [Extending a turn at Stop](#extending-a-turn-at-stop)
- [What a command hook receives](#what-a-command-hook-receives)
- [Define hooks in Python](#define-hooks-in-python)
- [Examples](#examples)
- [HookResult reference](#hookresult-reference)
- [Related](#related)

## Quick start

Create `~/.zrb/hooks.json` (every project) or `./.zrb/hooks.json` (one project):

```json
[
  {
    "name": "log-session-start",
    "events": ["SessionStart"],
    "type": "command",
    "config": {
      "command": "echo \"Session started at $(date)\" >> /tmp/zrb-hooks.log",
      "shell": true
    }
  }
]
```

More complete examples are in [`examples/llm-hooks`](../../examples/llm-hooks/README.md) (`.zrb/hooks.json` for JSON hooks, `.zrb/hooks/custom_hook.hook.py` for a Python hook) and under [Examples](#examples).

## Which hook should I write?

| I want to… | Use | Event |
| --- | --- | --- |
| Log or notify when something happens | A `command` hook | Any observe-only event |
| Add facts to the model's context | A `command` hook printing plain text | `SessionStart`, `UserPromptSubmit` |
| Block or pre-approve a tool call | A `command` hook returning `permissionDecision` | `PreToolUse` |
| Rewrite a tool's arguments or a command's argument | `updatedInput` or `command_args` | `PreToolUse`, `PreCommand` |
| Make the model double-check its answer | A `Stop` hook returning `systemMessage` or `decision: "block"` | `Stop` |
| Use an LLM to judge something | A `prompt` hook (one call) or an `agent` hook (with tools) | Any |
| Keep state or call zrb internals | A Python hook in a `*.hook.py` file or `append_hook_factory` | Any |

## Where hooks live

Hooks are discovered automatically in the locations below, in this order. Nothing overrides anything: every hook found is registered, and load order only breaks ties between hooks of equal [priority](#priority-and-order).

| Location | What it holds |
| --- | --- |
| Plugin dirs: `hooks.json` and `hooks/` | Under each `ZRB_LLM_PLUGIN_DIRS` entry (the bundled `llm_plugin` is checked too, but ships no hooks) |
| `~/.claude/hooks.json`, `~/.claude/hooks/` | Claude Code compatibility, user level |
| `~/.claude/settings.json`, `~/.claude/settings.local.json` | Claude Code compatibility: only the nested `hooks` block is read; other keys are ignored |
| `~/.zrb/hooks.json`, `~/.zrb/hooks/` | User-level hooks |
| The same six locations in every directory from the filesystem root down to the current directory | Project hooks (`./.claude/...`, `./.zrb/hooks.json`, `./.zrb/hooks/`) |
| `ZRB_HOOKS_DIRS` | Extra colon-separated (semicolon on Windows) directories |

- A directory location is scanned for `.json`, `.yaml`/`.yml` and `*.hook.py` files.
- A `*.hook.py` module defines `register(manager)` (or `register_hooks(manager)`), called with the `HookManager` so it can `manager.add_hook(...)` Python hooks. The shape is in `examples/llm-hooks/.zrb/hooks/custom_hook.hook.py`.
- Hooks that Claude Code and drop-in tools (such as peon-ping) register inside `settings.json` are picked up automatically. To hear replies and approval prompts without an external tool, zrb's own [speech](voice-and-camera.md#speech) reads them aloud.
- Five subsystem knobs apply to all hooks, independent of each hook's own `enabled` and `timeout`: the `ZRB_HOOKS_ENABLED` master switch, `ZRB_HOOKS_DIRS`, the default `ZRB_HOOKS_TIMEOUT`, the TUI's `ZRB_HOOKS_EXIT_TIMEOUT`, and the `ZRB_LLM_HOOKS` name allowlist. Defaults are in [LLM Tools & Extensions → LLM Hooks Configuration](../configuration/llm-tools.md#llm-hooks-configuration).

## Events

| Event | When it fires / what it can do | Can Block? |
| --- | --- | --- |
| `SessionStart` | Chat session begins. `source` is `startup` (fresh history) or `resume` (continued). Can inject `additionalContext`, which joins the saved history, so the same context is not added again while it already opens that history | No |
| `SessionEnd` | **Terminal** — fires once when the chat session ends (`/exit`, EOF, Ctrl+C), not per turn; use `Stop` for per-turn work. In the web chat it fires once per conversation when the server releases it (the conversation is removed or evicted, or the server shuts down). Matches on `source` (always `other`); `event_data.reason` is `exit` | No |
| `UserPromptSubmit` | Before the LLM processes text. Matches on the `prompt` field. Can inject `additionalContext`, which rides in the turn's `<live-context>` block as a `<hook-context source="UserPromptSubmit">` section — never in the user's own text, and a `<live-context>` or `<hook-context>` tag inside it is rendered as text so it cannot end the block early; can halt the turn (`continue: false`) | **Yes** |
| `PreCommand` | Before a UI command runs (chat TUI). A block cancels the command; can rewrite its argument via `command_args` | **Yes** |
| `PostCommand` | After a recognized UI command runs. Carries `command_handled` | No |
| `PreToolUse` | Before **every** tool call. `permissionDecision` is `deny` (block), `allow` (auto-approve), `ask` (force the approval prompt), or `defer` (no opinion), plus a reason; `updatedInput` replaces the tool's input | **Yes** |
| `PostToolUse` | After a tool succeeds. Can block the result (`decision: "block"`) or replace it (`updatedToolOutput`) | **Yes** |
| `PostToolUseFailure` | After a tool raises. Carries `error` | No |
| `PermissionRequest` | A tool call reaches an interactive approval prompt (only when the user is actually asked — not for auto-approved/YOLO/policy-allowed calls). Can auto-resolve via `hookSpecificOutput.decision.behavior` (`allow`/`deny`) | **Yes** |
| `PermissionResolved` | The interactive approval's answer is known. Carries `tool` and `approved` (`true` for an approval, `false` for a denial — including a call nobody answered, which is denied before it is announced; `null` only when an approval channel returns no verdict). Observe-only — it cannot change the decision | No |
| `Notification` | System notifications (`message`, `title`, `notification_type`). `AskUserQuestion` fires one with `notification_type='elicitation_dialog'` when it blocks for an answer | No |
| `Stop` | A turn finishes and control returns to the user — the per-turn "done" signal. Can **block-to-continue** (`decision: "block"` + `reason`), extend the turn with `systemMessage` (+ `replaceResponse`), or end it with `continue: false`. See [Extending a Turn](#extending-a-turn-at-stop) | **Yes** |
| `StopFailure` | A turn ends on an unrecoverable API error. Observe-only; matches on `error_type` (`rate_limit`, `overloaded`, `server_error`, `context_length`, `authentication_failed`, `invalid_request`, `model_not_found`, `unknown`) | No |
| `PreCompact` | Before history summarization (`trigger: "auto"`). Can inject `additionalContext`; can **block** compaction (`decision: "block"` / exit 2) to skip summarization for the turn | **Yes** |
| `PostCompact` | After history summarization completes (`trigger: "auto"`). Can inject `additionalContext` | No |
| `SubagentStart` | A sub-agent (delegation) begins. Observe-only; matches on `agent_type` (the delegated agent's name); also carries `agent_id` | No |
| `SubagentStop` | A sub-agent finishes (success or error). Observe-only; same `agent_type`/`agent_id` as its `SubagentStart` | No |
| `Idle` | zrb-specific: the chat has sat quiet for `ZRB_LLM_IDLE_COMPACTION_DELAY_MINUTES` after a turn (default 15), once per quiet spell, just before the idle compaction. Observe-only; carries `quiet_minutes`. Turned off with that setting at `0`. The web chat fires it per conversation from a quiet timer, without the idle compaction. The memory reviewer uses it to review the turns it is holding | No |
| `Emotion` | zrb-specific, with [`ZRB_LLM_EMOTION_ENABLED`](../configuration/llm-voice-camera.md#emotion) on: an emotion read from the user's prompt or the model's reply. Observe-only; matches on `emotion_source`. See [Emotion](#emotion) | No |

`PreCommand` and `PostCommand` fire when the user runs any built-in or custom command token (`/save`, `/exit`, a custom `>` redirect, and so on; not only `/`-prefixed), exposed as `command_name` and `command_args`. Plain chat messages do **not** fire them.

### Rewrite a command's argument

A `PreCommand` hook rewrites the command's argument by returning `command_args`: the token is kept, the argument swapped. For example, redirect a model switch:

```python
async def downgrade_opus(ctx):
    if ctx.command_name == "/model" and "opus" in (ctx.command_args or "").lower():
        return HookResult(modifications={"command_args": "sonnet"})  # opus -> sonnet
    return HookResult()
```

A command hook does the same by printing `{"command_args": "sonnet"}` on stdout. The highest-priority hook that sets `command_args` wins.

### Emotion

With `ZRB_LLM_EMOTION_ENABLED` on, the model opens each reply with an emoji for how it feels (😊 😢 😠 😮 😌 🙂), which zrb takes out of the reply before anything shows or keeps it. While speech is on, the reply's own `emotion` field names the tone instead and no emoji is asked for; the hook fires from that field when the turn ends. With `ZRB_LLM_DICTATION_DETECT_EMOTION_ENABLED` on, dictation also hears the tone each prompt is said in.

Each source fires `Emotion` once, with:

- `emotion`: VRM 1.0's preset expression names (`happy`, `sad`, `angry`, `surprised`, `relaxed`, `neutral`).
- `emotion_source`: `user` or `assistant`. The user's fires with the start of the reply, just before the reply's own.

An emoji the user types is just text and fires nothing. An avatar shows one like this:

```python
from zrb.builtin import llm_chat
from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent

def show_emotion(hooks):
    async def hook(context):
        send_to_avatar(context.emotion_source, context.emotion)
        return HookResult()

    hooks.add_hook(hook, events=[HookEvent.EMOTION])

llm_chat.append_hook_factory(show_emotion)
```

A command hook reads `CLAUDE_EMOTION` and `CLAUDE_EMOTION_SOURCE`. The hook runs while the reply streams, so make a slow command hook `async`. The setting is on [LLM Voice & Camera](../configuration/llm-voice-camera.md#emotion).

## The hook file format

A hook file is a JSON or YAML list of hook objects (or one object):

```json
{
  "name": "hook-name",
  "events": ["EventName"],
  "type": "command|prompt|agent",
  "config": {
    // Type-specific configuration
  },
  "description": "Optional description",
  "matchers": [
    {
      "field": "field.path",
      "operator": "equals|not_equals|contains|regex|glob|starts_with|ends_with",
      "value": "value to match",
      "case_sensitive": true
    }
  ],
  "async": false,
  "enabled": true,
  "timeout": 30,
  "env": {
    "KEY": "value"
  },
  "priority": 0
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `name` | string | Yes | Unique hook identifier |
| `events` | array | Yes | Events to attach to |
| `type` | string | Yes | `command`, `prompt` or `agent` |
| `config` | object | Yes | Type-specific settings (see [Hook types](#hook-types)) |
| `description` | string | No | Human-readable description |
| `matchers` | array | No | Conditions that filter when the hook runs ([Matchers](#matchers-when-a-hook-runs)) |
| `async` | boolean | No | Fire and forget in the background, without blocking the event (default `false`). `command` and `agent` hooks honor it; a background hook cannot block or return modifications. `prompt` hooks always run synchronously |
| `enabled` | boolean | No | Whether the hook is active (default `true`) |
| `timeout` | number | No | Seconds; see [Timeouts](#timeouts) |
| `env` | object | No | Environment variables to inject |
| `priority` | number | No | Higher runs earlier (default `0`); see [Priority and order](#priority-and-order) |

### Timeouts

- **A synchronous hook past its `timeout` is cancelled.** A `command` hook's process is killed, and zrb waits up to 5 seconds for it.
- **Defaults in zrb's own hook files:** `command` 600 s, `prompt` 30 s, `agent` 60 s. A hook loaded from a Claude-format `settings.json` without a `timeout` gets `ZRB_HOOKS_TIMEOUT` (30000 ms) instead.
- **Detached (`async`) hooks** are bounded the same way: one that declares no `timeout` gets `ZRB_HOOKS_TIMEOUT`, so a hung one frees its concurrency slot instead of holding it for the session.
- **Quitting the chat TUI** gives hooks still running up to `ZRB_HOOKS_EXIT_TIMEOUT` (2000 ms) before they are cancelled: once for a `Stop` fired by Ctrl+C, then once shared by `SessionEnd` and the detached hooks still running, so a slow `SessionEnd` hook leaves the detached ones none. An agent hook (the memory reviewer) gets no more: the quit names what it is finishing and what it stopped, and a memory review cut there keeps its turns queued on disk.
- **A one-shot `zrb llm chat "…"`** still waits an agent hook's own `timeout`, since nobody is at a prompt.

## Hook types

| Type | Use it for |
| --- | --- |
| `command` | Shell scripts and system commands |
| `prompt` | One LLM call: analysis, content filtering |
| `agent` | Multi-step analysis with tools |

### Command hooks

```json
{
  "name": "security-check",
  "events": ["PreToolUse"],
  "type": "command",
  "config": {
    "command": "python3 /path/to/security_check.py",
    "shell": true,
    "working_dir": "/optional/working/dir"
  },
  "matchers": [
    {
      "field": "tool_name",
      "operator": "equals",
      "value": "dangerous_tool"
    }
  ],
  "priority": 100
}
```

With no explicit `timeout`, this runs at the `command` default of 600 seconds. Commands run under `/bin/sh`, which is often not bash, so stick to POSIX syntax (`case`, `[ ]`) rather than `[[ ]]`.

| `config` field | Type | Meaning |
| --- | --- | --- |
| `command` | string | Shell command to execute |
| `shell` | boolean | Accepted for compatibility (default `true`); the command always runs through the shell |
| `working_dir` | string | Working directory (optional; defaults to the session's working directory) |

**Input: environment variables and stdin.** Both Claude Code hook styles work. The `CLAUDE_*` [environment variables](#what-a-command-hook-receives) are set, and the Claude-shaped payload is written to **stdin** as JSON (`hook_event_name`, `session_id`, `cwd`, and so on). Tool events and `PermissionRequest` add `tool_name` and `tool_input`; `PermissionResolved` adds `tool` and `approved`; `PostToolUse` adds `tool_response`; `Stop` adds `last_assistant_message`, the turn's response text.

```bash
event=$(cat)                                    # read the JSON payload from stdin
name=$(echo "$event" | jq -r .hook_event_name)  # e.g. "Stop"
```

**Output: stdout.** Print a JSON object (`{"decision": ...}`, `{"permissionDecision": ...}`, and so on) to control behavior. For `SessionStart` and `UserPromptSubmit`, **plain (non-JSON) stdout is injected as `additionalContext`**, as in Claude Code. `echo "Current branch: $(git branch --show-current)"` adds that line to the model's context; for `UserPromptSubmit` it becomes a labelled section of that turn's `<live-context>` block, and the message you typed is sent, stored and shown unchanged.

### Prompt hooks

Run one LLM call for analysis or a decision.

```json
{
  "name": "safety-review",
  "events": ["UserPromptSubmit"],
  "type": "prompt",
  "config": {
    "user_prompt_template": "Review this user prompt for safety: {{prompt}}",
    "system_prompt": "You are a safety reviewer. If the prompt is harmful, reply only with {\"decision\": \"block\", \"reason\": \"<why>\"}; otherwise reply only with {}.",
    "model": "openai:gpt-4o-mini",
    "temperature": 0.0
  }
}
```

| `config` field | Type | Meaning |
| --- | --- | --- |
| `user_prompt_template` | string | Template with `{{variable}}` substitution |
| `system_prompt` | string | System prompt for the LLM |
| `model` | string | Model to use (for example `openai:gpt-4o-mini`); omit to use the current run's model, else `ZRB_LLM_MODEL` |
| `temperature` | number | Accepted (default `0.0`) but not currently passed to the model |

**Template variables.** Any string, number or boolean field of the hook context works as `{{field}}`. The useful ones:

- `{{prompt}}`: the user's input text (`UserPromptSubmit`)
- `{{session_id}}`, `{{cwd}}`, `{{hook_event_name}}`
- `{{tool_name}}`: the tool name (tool events)
- `{{last_assistant_message}}`: the turn's response text (`Stop`)
- `{{command_name}}`, `{{command_args}}` (`PreCommand`, `PostCommand`)

Dict fields such as `tool_input` and `metadata` are **not** substituted; the placeholder stays as written.

**Output.** The hook's effect comes from the model's reply. When the reply is a JSON object it is read as the hook's decision (`{"decision": "block", "reason": "..."}`, `{"systemMessage": "..."}`, and so on), exactly like a command hook's stdout. Any other reply has no effect.

### Agent hooks

Run a tool-using agent for complex analysis.

```json
{
  "name": "agent-review",
  "events": ["PreToolUse"],
  "type": "agent",
  "config": {
    "system_prompt": "You are a security agent. Review tool calls for safety.",
    "tools": ["Read", "WebFetch"],
    "model": "openai:gpt-4o"
  }
}
```

| `config` field | Type | Meaning |
| --- | --- | --- |
| `system_prompt` | string | System prompt for the agent |
| `tools` | array | Tool names; Claude-compatible aliases are honored (`"Bash"` maps to `Shell`). Names resolve against zrb's own tool set, including config-gated tools such as the memory ones (`SearchMemory`, `Remember`, `Forget`), which exist only while their feature is on. A tool's `[SYSTEM SUGGESTION]` error comes back as a tool result the hook's model can react to, rather than aborting the hook run |
| `model` | string | Model to use (for example `openai:gpt-4o`); omit to use the current run's model, else `ZRB_LLM_MODEL` |
| `auto_approve` | boolean | Run the agent with YOLO so its tool calls execute instead of waiting for approval (default `false`). A hook has no approval channel, so without this a tool call comes back as a deferred request and never runs. It is safe only because `tools` is the whole surface the agent can reach |
| `thinking` | boolean or string | This hook's own thinking, in the words of `ZRB_LLM_THINKING`: `true`, `false`, or an effort (`minimal`, `low`, `medium`, `high`, `xhigh`, `max`). Omit it to use `ZRB_LLM_THINKING`; `false` is a value and turns thinking off for this hook alone. Effort caveats: [Built-in hooks → Model, thinking and timeout per hook](built-in-hooks.md#model-thinking-and-timeout-per-hook) |
| `render_policy` | object | How this hook's transcript is cut; see [Built-in hooks → How an agent hook reads the turn](built-in-hooks.md#how-an-agent-hook-reads-the-turn). An unknown field is refused rather than ignored |
| `read_paths` | array | The paths this hook's tools may read; empty leaves the policy in force alone |

**`read_paths` is set in code, not in a hook file.** Because `auto_approve` means nothing asks a user about the files the hook opens, `read_paths` is the boundary it is given instead.

- Naming a list switches the sandbox on for that hook's run alone, even where the deployment runs its chats uncontained. A boundary a config can silently undo is not a boundary.
- The deployment's deny-read list stays the floor under it.
- The built-in hooks that read declare their reach: the memory reviewer and the finish gate name the roots their turn could write (the project, the worktree dir and the temp dir). A `Read` that checks a claim against the code the turn touched lands; a read of the rest of the machine is refused with those roots named.
- A hook may not pair `read_paths` with a shell or a delegate. The allow-list is enforced where a path is an argument, while a command reads whatever the OS sandbox lets it read. Such a hook is refused at its first run with the tool named. A tool that declares no capability is refused the same way, because a plugin or an MCP server names its own arguments and an untagged tool could open exactly what the list exists to keep shut.

The agent's user turn is the event payload: for `Stop`, the turn's transcript; otherwise the event data as text. Its reply is read like a prompt hook's: a JSON object is the hook's decision, anything else has no effect.

If every name in `tools` fails to resolve (usually because their feature is off, for example the memory tools while `LLM_MEMORY_ENABLED` is `false`), the hook skips its LLM call. A hook that wants no tools leaves `tools` empty and is unaffected.

A runnable version of this snippet is `security-review-agent-example` in `examples/llm-hooks/.zrb/hooks.json`, shipped `enabled: false` because an agent hook on `PreToolUse` adds a model round-trip to every matching tool call.

## Matchers: when a hook runs

Matchers restrict when a hook runs. Several matchers on one hook use AND logic: all must match.

| Operator | Meaning |
| --- | --- |
| `equals` | Exact match |
| `not_equals` | Not equal to the value |
| `contains` | Contains the substring |
| `starts_with` | Starts with the string |
| `ends_with` | Ends with the string |
| `regex` | Matches the regular expression |
| `glob` | Matches the glob pattern |

`field` is any hook-context field, with dot notation into nested values (for example `tool_input.path`). A field that does not exist resolves to nothing, so the matcher fails:

| Field | Description |
| --- | --- |
| `tool_name` | Name of the tool being called |
| `tool_input.<arg>` | One tool argument, e.g. `tool_input.path` for `Read`/`Write`/`Edit` |
| `prompt`, `source`, `trigger`, `notification_type`, `agent_type`, `error_type`, `command_name` | The per-event fields named in the [lifecycle table](#events) |
| `metadata.<key>` | A key of the `metadata` dict — empty in zrb's own runs; set only when you call `execute_hooks(metadata=...)` yourself |
| `event_data.<key>` | A key of the raw event payload, e.g. `event_data.wrote_files` on `Stop` |

Comparisons are case-sensitive unless a matcher sets `case_sensitive: false`. This hook runs only for a `Write` under `/etc/`:

```json
{
  "matchers": [
    { "field": "tool_name", "operator": "equals", "value": "Write" },
    { "field": "tool_input.path", "operator": "starts_with", "value": "/etc/" }
  ]
}
```

### Tool names

Built-in tools use Claude-compatible names (`Read`, `Write`, `Edit`, `Grep`, `Glob`, `LS`, `Shell`, `WebFetch`, `WebSearch`, `TodoWrite`, `TodoRead`, and so on), so a Claude matcher keyed on a tool name works as is. Where a zrb name differs, the Claude name is accepted as an **alias** on `tool_name` matchers:

| zrb tool | also matches |
| --- | --- |
| `Shell` (the default shell tool) | `Bash` |
| `DelegateToAgent` | `Task` |

- Aliases apply to positive operators (`equals`, `regex`, `contains`, ...). A `not_equals` matcher compares against the literal name only, so an exclusion is never silently widened.
- Background delegation is `DelegateToAgent(background=true)`, so match `DelegateToAgent` (or its `Task` alias).

## Priority and order

Hooks run sequentially, higher `priority` first (default `0`), so critical hooks run before others. Here `security-check` runs before `logging`:

```json
[
  {
    "name": "security-check",
    "priority": 100,
    ...
  },
  {
    "name": "logging",
    "priority": 10,
    ...
  }
]
```

- Equal priorities keep their registration order.
- A hook registered from code can take the front of that order with `index=0`; leaving `index` out appends:

  ```python
  hook_manager.add_hook(queue_the_line, events=[HookEvent.STOP], index=0)
  ```

- `index` is a place, not a promise: a higher `priority` still runs first, and every global hook runs ahead of every event hook. There is no separate `append_hook` (see R6 in [Framework Conventions](../contributing/framework-conventions.md)).
- Speech uses `index=0`: its `Stop` hook only queues a sentence, so it runs ahead of a `Stop` judge that spends a model call reading the whole turn.

## Decisions: block, allow, rewrite

### Block with exit code 2 or `decision: "block"`

Block by exiting `2`, or by printing a JSON object with `"decision": "block"` (for example `{"decision": "block", "reason": "Operation requires manual approval"}`):

```bash
#!/bin/bash
echo '{"decision": "block", "reason": "Dangerous operation blocked"}'
exit 2
```

The block reason is taken, in this precedence, from a `reason` in stdout JSON, from stderr (the Claude convention, for example `echo "reason" >&2; exit 2`), or from plain stdout text.

A block is honored only on the events marked **Yes** in the [events table](#events) (`UserPromptSubmit`, `PreCommand`, `PreToolUse`, `PostToolUse`, `PermissionRequest`, `Stop`, `PreCompact`). On an observe-only event (such as `PermissionResolved`, `Notification`, `SessionStart` or `SubagentStop`) it is ignored and the remaining hooks for that event still run.

### Halt the run with `continue: false`

Unlike a per-event block, `continue: false` (with an optional `stopReason`) unconditionally stops all processing, on any event:

```bash
echo '{"continue": false, "stopReason": "Quota exhausted"}'
```

On `UserPromptSubmit` the turn ends before the model runs. On `Stop` it ends the turn, overriding any block-to-continue or `systemMessage` extension.

### Decide a tool call in `PreToolUse`

`PreToolUse` hooks control a tool call through `permissionDecision` (top-level or nested under `hookSpecificOutput`):

| `permissionDecision` | Effect |
| --- | --- |
| `deny` | Block the call; show `permissionDecisionReason` to the model |
| `allow` | Auto-approve; skip the approval prompt entirely |
| `ask` | Force the interactive approval prompt, overriding any tool-policy or permission `ALLOW` and YOLO auto-approve (an explicit `DENY` still wins) |
| `defer` | No opinion; let the normal approval flow decide |

`ask` only forces a prompt for tools that go through the approval cascade; elsewhere it degrades to proceed (see [Differences from Claude Code](claude-compatibility.md#differences-from-claude-code), row 5). A hook that forces a prompt on every tool call:

```json
{
  "name": "require-approval",
  "events": ["PreToolUse"],
  "type": "command",
  "config": {
    "command": "echo '{\"hookSpecificOutput\": {\"hookEventName\": \"PreToolUse\", \"permissionDecision\": \"ask\", \"permissionDecisionReason\": \"Requires manual approval\"}}'"
  }
}
```

How this interacts with permission rules and YOLO is in [Permissions → The precedence chain](permissions.md#the-precedence-chain).

### Rewrite a tool's input with `updatedInput`

`updatedInput` is the call's **new** input, not a patch on the old one: what the hook returns is what the tool receives, so a key the hook leaves out is gone. Returning `{}` sends the call with no arguments at all. That absence is how a hook removes an argument; an approval or sanitization hook drops `dangerously_skip_sandbox` by not naming it:

```json
{"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": {"command": "ls -la"}}}
```

- A hook that changes one argument and keeps the rest returns the whole input with that one changed; the payload it receives already carries it as `tool_input`.
- An explicit `null` is a value the tool receives, because some tools take one. Drop a key by leaving it out, never by setting it to `null`.
- This is Claude's contract, where `updatedInput` replaces the whole input too.
- The rewrite lands before the approval cascade runs, so the judge, the rules, the `Command:` line and the sandbox all see the new input. A working example is [Rewrite Shell commands with rtk](#example-rewrite-shell-commands-with-rtk).

## Extending a turn at Stop

A `Stop` hook can return a `systemMessage` to trigger more LLM work when a turn finishes (for example, noting a decision down).

> **Key it on `Stop`, not `SessionEnd`.** `SessionEnd` fires once, when the chat session ends, so a per-turn hook keyed on it runs exactly once instead of every turn.

| Mode | `replaceResponse` | Behavior |
| --- | --- | --- |
| **Side effects** | `False` (default) | The extended turn runs; the original response is returned to the user |
| **Transform** | `True` | The extended turn's response becomes the final response |

How it works:

1. At `Stop`, a hook returns `systemMessage` (or `decision: "block"` plus `reason`).
2. The turn extends with that message as a new user prompt, and the model acts on it.
3. The user gets the original response when `replaceResponse` is false, or the extended one when it is true (always, for block-to-continue).

### Side effects mode (default)

Use it for actions that should happen invisibly to the user: logging, notifications, background tasks.

```python
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent

_extended_turns: set[str] = set()

async def decision_hook(context: HookContext) -> HookResult:
    """Ask for the turn's decision to be recorded - user sees the original response."""
    if context.event != HookEvent.STOP:
        return HookResult()
    # Stop fires again when the extended turn ends; extend only once per turn.
    turn_id = context.event_data.get("turn_id")
    if turn_id in _extended_turns:
        return HookResult()
    _extended_turns.add(turn_id)
    # User receives the ORIGINAL response, not the record acknowledgment
    return HookResult(
        success=True,
        modifications={
            "systemMessage": "Record this turn's decision and its reason in docs/decisions.md, or say there was none.",
            # "replaceResponse": False is the default
        },
    )
```

`Stop` fires again when the extended turn finishes, so a hook that returns a `systemMessage` every time re-extends the turn until the cap of 8 consecutive extensions. `event_data["turn_id"]` stays the same across one turn's extensions, which makes it the guard.

### Transform mode

Use it for summarization, formatting, sanitization and other post-processing of the final response:

```python
async def summarize_hook(context: HookContext) -> HookResult:
    """Summarize long responses - user sees the summary."""
    if context.event == HookEvent.STOP:
        output = context.event_data.get("output", "")
        if len(str(output)) > 1000:
            # Extended turn's response replaces original
            return HookResult(
                success=True,
                modifications={
                    "systemMessage": f"Summarize this response under 500 chars: {output[:500]}",
                    "replaceResponse": True,
                },
            )
    return HookResult()
```

### Block to continue (Claude compatible)

A `Stop` command hook can also force another turn the Claude way: exit 2 (or `decision: "block"`) with a `reason`, which is injected as the next prompt. A consecutive-block cap (8) prevents infinite loops, and `stop_hook_active` is set on the payload once a continuation is in progress so the hook can detect it.

### In a JSON hook

A JSON hook returns the same keys: a command hook prints `{"systemMessage": "...", "replaceResponse": true}` on stdout, and a prompt or agent hook's model replies with that object. A JSON hook has no per-turn state to guard with, so it re-extends every `Stop` up to the cap. Block-to-continue fits it better: `stop_hook_active` in the stdin payload tells it a continuation is already running.

```json
{
  "name": "turn-summary",
  "events": ["Stop"],
  "type": "command",
  "config": {
    "command": "jq -e '.stop_hook_active' >/dev/null || { echo 'Summarize your last answer in three bullet points.' >&2; exit 2; }"
  }
}
```

## What a command hook receives

Command hooks receive these environment variables automatically (besides the [stdin payload](#command-hooks)):

| Variable | Description |
| --- | --- |
| `CLAUDE_HOOK_EVENT`, `CLAUDE_HOOK_EVENT_NAME` | The hook event name (e.g., `PreToolUse`) |
| `CLAUDE_CWD` | Current working directory |
| `CLAUDE_TRANSCRIPT_PATH` | Path to transcript file |
| `CLAUDE_PERMISSION_MODE` | Current permission mode |
| `CLAUDE_PROJECT_DIR` | Best-guess project root directory (the session's working directory) |
| `CLAUDE_PLUGIN_ROOT` | The plugin directory the hook was loaded from; empty for non-plugin hooks |
| `CLAUDE_EVENT_DATA` | Full event data as JSON string. Dropped when over 16 KiB, which a `Stop` payload (it carries the history) usually is; read `last_assistant_message` instead |
| `CLAUDE_LAST_ASSISTANT_MESSAGE` | The turn's response text (for `Stop`) |
| `CLAUDE_TOOL_NAME` | Tool name (for tool events) |
| `CLAUDE_TOOL_INPUT` | Tool input as JSON string |
| `CLAUDE_PROMPT` | User prompt (for prompt events) |
| `CLAUDE_COMMAND_NAME` | Command token, e.g. `/save` or `>` (for `PreCommand`/`PostCommand`) |
| `CLAUDE_COMMAND_ARGS` | Text after the command token (for `PreCommand`/`PostCommand`) |
| `CLAUDE_COMMAND_HANDLED` | Whether a handler consumed the command (for `PostCommand`) |
| `CLAUDE_MESSAGE`, `CLAUDE_TITLE`, `CLAUDE_NOTIFICATION_TYPE` | Notification fields (for `Notification`) |
| `CLAUDE_AGENT_ID` | Sub-agent id (for `SubagentStart`/`SubagentStop`) |
| `CLAUDE_EMOTION`, `CLAUDE_EMOTION_SOURCE` | The emotion and whose it is, `user` or `assistant` (for `Emotion`) |

- Every value is capped at 16 KiB; a longer one is left unset rather than truncated. Event-specific variables are set only when the event carries that field.
- The session identifier is available in the stdin JSON payload (`session_id`) but is not exposed as an environment variable.

Example use in a hook file:

```json
{
  "config": {
    "command": "echo \"Tool $CLAUDE_TOOL_NAME called with: $CLAUDE_TOOL_INPUT\" >> /tmp/audit.log"
  }
}
```

## Define hooks in Python

### Scoped to one task: `append_hook_factory`

To attach hooks to one `LLMTask` or `LLMChatTask`, use its `append_hook_factory(*factory)` method, where each factory is `Callable[[HookManager], None]`. For the built-in `zrb llm chat`, that task is `llm_chat`:

```python
from zrb.builtin.llm.chat import llm_chat
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.hook.contracts.types import HookEvent

async def my_hook(context: HookContext) -> HookResult:
    print(f"Session {context.source}")
    return HookResult()

def register_my_hooks(hm: HookManager) -> None:
    hm.add_hook(my_hook, events=[HookEvent.SESSION_START])

llm_chat.append_hook_factory(register_my_hooks)
```

The two task classes isolate differently:

- **`LLMChatTask`** builds a **fresh** `HookManager` per execution and replays every registered factory onto it each time, so one chat session's hooks never leak into the next.
- **`LLMTask`** holds a **persistent** manager. The *first* `append_hook_factory` call swaps the process-wide default for a fresh task-local manager (later calls apply to that same manager), unless a different manager was passed to the constructor's `hook_manager=` argument, which is never swapped. This keeps per-task hooks from silently mutating global state. The task-local manager still loads the filesystem hooks (every manager scans the [hook locations](#where-hooks-live)), but no longer sees hooks registered in code on the global `hook_manager`.

### Shared: the global `hook_manager`

The `hook_manager` singleton is the default manager of every `LLMTask` that has no task-local one. It is **not** used by `LLMChatTask` (`zrb llm chat` included), which builds a fresh manager per session unless given `hook_manager=`.

- To reach every chat session and task alike, put the hook in a `*.hook.py` file under a [hook location](#where-hooks-live), since every manager loads those, or in a skill's frontmatter `hooks:` block, which every manager replays ([Skills](skills.md)).
- A hook registered in code on the singleton (`hook_manager.add_hook(...)`) reaches the `LLMTask` runs that use it, and no chat session.

```python
from zrb.llm.capabilities.hook.manager import hook_manager
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent

async def block_production_writes(context: HookContext) -> HookResult:
    """Block writes to production config files."""
    # `event_data`'s shape for PRE_TOOL_USE is {"tool": name, "args": {...}, "call_id": ...}.
    # `tool` is the display name the agent sees, e.g. "Write" for write_file, not the
    # Python function name.
    if context.event_data.get("tool") == "Write":
        path = context.event_data.get("args", {}).get("path", "")
        if "prod_config" in path:
            return HookResult.block("Cannot modify production config.")
    return HookResult(success=True)

# Register the hook
hook_manager.add_hook(block_production_writes, events=[HookEvent.PRE_TOOL_USE])
```

### A programmatic hook with priority

Here `HookConfig` carries only metadata (priority, matchers); the callable is the hook. Its required `type` and `config` fields take an inert placeholder, as `hook_manager` does internally for manually registered hooks:

```python
from zrb.llm.capabilities.hook.contracts.schema import CommandHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookType

async def critical_security_check(context: HookContext) -> HookResult:
    # ... security check logic ...
    return HookResult(success=True)

hook_manager.add_hook(
    critical_security_check,
    events=[HookEvent.PRE_TOOL_USE],
    config=HookConfig(
        name="critical-security",
        events=[HookEvent.PRE_TOOL_USE],
        type=HookType.COMMAND,
        config=CommandHookConfig(command=""),  # unused: the callable above is the hook
        priority=100,  # Run first
        timeout=5,
    )
)
```

## Examples

More JSON hooks are in [`examples/llm-hooks`](../../examples/llm-hooks/README.md); the smallest is the [Quick start](#quick-start).

### Example: block dangerous tools

```json
[
  {
    "name": "block-rm-rf",
    "events": ["PreToolUse"],
    "type": "command",
    "priority": 100,
    "matchers": [
      {
        "field": "tool_name",
        "operator": "equals",
        "value": "Shell"
      }
    ],
    "config": {
      "command": "case \"$CLAUDE_TOOL_INPUT\" in *'rm -rf'*) echo '{\"decision\": \"block\", \"reason\": \"Destructive command blocked\"}'; exit 2;; esac",
      "shell": true
    }
  }
]
```

### Example: rewrite Shell commands with rtk

`rtk` is a third-party CLI proxy that compacts command output before an agent reads it. It ships a `PreToolUse` hook that speaks the same JSON contract zrb speaks, so the rewrite costs no zrb code and no Python:

```json
[
  {
    "name": "rtk-rewrite",
    "description": "Rewrite a Shell command to its rtk form before zrb judges it.",
    "events": ["PreToolUse"],
    "type": "command",
    "matchers": [
      { "field": "tool_name", "operator": "equals", "value": "Shell" }
    ],
    "config": { "command": "rtk hook claude" }
  }
]
```

The host argument names the CLI whose contract to follow; `claude` is the right one here, because zrb models its hook payloads on Claude Code. The command reads the payload on stdin and prints the rewrite as `updatedInput`:

```json
{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecisionReason": "RTK auto-rewrite", "updatedInput": {"command": "rtk git status"}}}
```

zrb applies `updatedInput` before the approval cascade runs, so the judge, the permission rules, the `Command:` line and the sandbox all see `rtk git status`. You approve the command that runs. rtk sends no `permissionDecision`, so it never approves a call on its own and your rules still decide.

Check it on one command before registering the hook:

```bash
printf '{"tool_name":"Shell","tool_input":{"command":"git status"}}' | rtk hook claude
```

What it costs:

- **About 0.1 s per `Shell` call**, measured on macOS, paid even when the command comes back unchanged.
- **Compacted output loses detail.** `gh pr checks` collapses to a pass/fail count, without leg names, timings or job URLs. Use `rtk proxy <cmd>` when you need the raw text.
- **rtk records its own history outside the workspace** (`~/Library/Application Support/rtk/` on macOS). zrb's sandbox makes the workspace and temp writable only, so a sandboxed run is an untested combination.
- **A missing rtk changes nothing.** The hook fails, zrb records the failure and the command runs unchanged, and exit statuses survive the rewrite.

rtk is not part of zrb and is not installed in its CI, so this is user configuration: `~/.zrb/hooks.json` for every project, or `./.zrb/hooks.json` for one.

## HookResult reference

What a Python hook returns (and what a command hook's JSON maps onto):

| Return | Effect |
| --- | --- |
| `HookResult()` | No effect; continue normally |
| `HookResult(success=True, modifications={"systemMessage": msg})` | (`Stop`) Extend the turn; the original response is returned |
| `HookResult(success=True, modifications={"systemMessage": msg, "replaceResponse": True})` | (`Stop`) Extend the turn; the extended response is returned |
| `HookResult.block(reason)` | Block execution (exit code 2); on `Stop`, continue the turn with `reason` |
| `HookResult.block(reason, additional_context=...)` | Block with additional context |
| `HookResult(success=True, modifications={"continue": False, "stopReason": "..."})` | Halt the whole run (any event); ends the turn on `UserPromptSubmit` and `Stop` |
| `HookResult(success=True, modifications={"permissionDecision": "allow", ...})` | (`PreToolUse`) Allow tool execution |
| `HookResult(success=True, modifications={"permissionDecision": "deny", "permissionDecisionReason": "..."})` | (`PreToolUse`) Deny tool execution with a reason |
| `HookResult(success=True, modifications={"permissionDecision": "ask"})` | (`PreToolUse`) Force the approval prompt; `"defer"` means no opinion |
| `HookResult(success=True, modifications={"updatedInput": {...}})` | (`PreToolUse`) Replace the tool arguments; a key it omits is removed |
| `HookResult(success=True, modifications={"command_args": "..."})` | (`PreCommand`) Rewrite the command's argument |
| `HookResult(success=True, modifications={"hookSpecificOutput": {"additionalContext": "..."}})` | (`SessionStart`, `UserPromptSubmit`, `PreCompact`) Inject additional context; on `UserPromptSubmit` it lands in the turn's `<live-context>` block |
| `HookResult(success=True, modifications={"hookSpecificOutput": {"updatedToolOutput": "..."}})` | (`PostToolUse`) Replace the tool result |
| `HookResult(success=True, modifications={"hookSpecificOutput": {"decision": {"behavior": "allow"/"deny"}}})` | (`PermissionRequest`) Auto-resolve the permission |

## Related

- [Built-in hooks](built-in-hooks.md): the hooks zrb ships (memory reviewer, recall, finish-nudge) and the settings that tune them
- [Permissions](permissions.md): what `permissionDecision` overrides, and the full decision order
- [Approval](approval.md): the prompt that `ask` forces and that `PermissionRequest` and `PermissionResolved` observe
- [Claude Code Compatibility](claude-compatibility.md): what differs from Claude Code hooks
- [Skills](skills.md): a skill's frontmatter `hooks:` block
- [Plugins](plugins.md): ship hooks inside a plugin directory
- [Voice and Camera](voice-and-camera.md): the `Emotion` event and speech, which uses `index=0`
- [LLM Tools & Extensions](../configuration/llm-tools.md#llm-hooks-configuration): `ZRB_HOOKS_*` and `ZRB_LLM_HOOKS`
- [`examples/llm-hooks`](../../examples/llm-hooks/README.md): runnable JSON and Python hooks
- [Chat request tour](../architecture/chat-request-tour.md): where each event fires in a turn
- [Sandbox](sandbox.md): an agent hook's `read_paths` switches the sandbox on for that hook
- [Programming the Voice](programming-the-voice.md): speech and dictation hooks, written in Python
- [Component registries](component-registries.md): replace or extend a default component from `zrb_init.py`
- [Context and memory](context-and-memory.md): how long chats stay in budget and what the agent remembers
- [LLMTask reference](llm-task-reference.md): every `LLMTask` parameter and method
- [LLM tasks](llm-tasks.md): program the agent in Python and put it in a pipeline
- [LLMChatTask reference](llmchat-task-reference.md): every `LLMChatTask` parameter and builder method
- [Recipes](recipes.md): common changes to `zrb llm chat`, each in a few lines
- [Sub-agents](sub-agents.md): hand a focused job to a specialist agent
- [Tools](tools.md): built-in tools and how to add your own
- [Logging](../operations/logging.md): where diagnostics go and how to change them
- [LLM memory spec](../technical-specs/llm-memory.md): the exact design of persistent memory

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Hooks
