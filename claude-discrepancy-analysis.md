# Claude Code vs Zrb: Feature Discrepancy Analysis

> **Purpose**: Map the current Claude Code feature surface, assess where Zrb stands against each area, name the *substantive* difference even where the two overlap, and estimate the effort to close the gap.
>
> **Method**: Rewritten from scratch. Claude Code features come from the official documentation at `code.claude.com/docs` (CLI, commands, hooks, tools, permissions, settings, skills, sub-agents, workflows, sandboxing, worktrees, artifacts, code review, approvals, channels) and the changelog through **2.1.346 (2026-12-11)**, plus the tool set a live session exposes. Zrb features come from a direct read of `src/zrb/` at **4.13.0**, `docs/`, `docs/adr/`, and every changelog from 3.0.0 to 4.13.0. Every Zrb claim below is backed by a module that exists in the tree today.
>
> **Versions compared**: Zrb **4.13.0** · Claude Code **2.1.346**
>
> **Legend**
> - ✅ **Fully supported** — identical or functionally equivalent
> - 🟡 **Partially supported** — exists, with a named gap
> - ❌ **Not supported** — absent
> - 🔵 **Zrb-only** — Zrb has it; Claude Code does not
>
> **Reading note**: a shared ✅ rarely means *identical*. Claude Code is a managed, single-vendor product spanning terminal, desktop, web, mobile, IDE, Slack and cloud. Zrb is a self-hosted, any-provider Python framework in which the agent is one task type inside a DAG engine. The same capability is reached by different mechanisms with different edges, and each section names that difference rather than stopping at "both have it".

---

## What changed since the previous analysis (Zrb 3.0.0)

The previous edition compared Zrb 3.0.0. Forty-odd Zrb releases and a large stretch of Claude Code releases later, the picture moved on both sides.

**Gaps Zrb closed**

| Former gap | Closed by | Version |
| --- | --- | --- |
| No auto-mode classifier | Shell risk judge: a conversation-blind small-model verdict per `Shell` call, optional auto-approve of "safe" commands | 3.39–3.41, 4.11 |
| No cost view | `/usage [session\|today\|week\|all]` with per-model cost, cache share, per-tool, per-component, compaction and resume cost | 3.26–4.12 |
| Rewind off by default | `LLM_REWIND_ENABLED` defaults **on** | 3.8.0 |
| Background work was poll-only | A finished `Shell(background=True)` wakes the session that started it | 3.31.0 |
| No inter-agent messaging | `SendMessageToSubagent` / `SendMessageToParent`, steered into the live run or queued | 3.16.0 |
| Memory off by default, heavy to adopt | Journal replaced by an always-on memory store with reviewer/recall hooks | 3.33.0 |
| Limited runtime configuration | `/set <NAME> <value>` changes any setting live | 3.14.0 |
| No goal loop | `CreateGoal`/`UpdateGoal`/`ReadGoal` + finish-nudge judge + `/goal` | 4.9–4.10 |
| No agent browser | Playwright `Browser*` tools with a URL guard | 4.7.0 |
| Claude plugins only from a plain dir | Marketplace checkouts, installed plugins, claude.ai-synced skills, `$CLAUDE_CONFIG_DIR` | 3.38.0 |
| `Read` could not show images | `Read` returns PNG/JPEG/GIF/WebP to the model | 3.23.0 |

**Gaps Claude Code opened (or widened)**

- **Auto mode became the default** starting mode in terminal and VS Code, with a prose-configured classifier covering *every* action, not just shell.
- **Claude Ship**: `/ship`, `/steward`, `/autofix-pr`, Claude Approvals (`.claude/approvals.yml`), automatic GitHub Code Review, `ultrareview` in the cloud.
- **Artifact templates**: Design, Slides, Docs, Sheets, Whiteboards, Motion, Data; `/design`, `/design-sync`, connector-backed pages, comment auto-reply.
- **Agent view and background sessions**: `claude agents`, `--bg`, `/background`, `/fork`, a `daemon` supervisor, cross-session `SendMessage`/`ListAgents`.
- **Workflows** went from feature to platform: saved workflows, plugin-shipped workflows, `ultracode` effort, up to 256 concurrent agents.
- **Hooks** grew to ~35 events and five handler types (`command`, `http`, `mcp_tool`, `prompt`, `agent`).
- **Mods**: JavaScript plugin modules that add panes, bands, status lines and themes.
- **Channels** (Telegram, Discord, iMessage) push external events into a running session.

**Claims in the old edition that were simply wrong** (corrected here): Zrb already had an `acceptEdits`-style mode on Shift+Tab, per-fan-out `isolate_worktree`, Mermaid/KaTeX rendering in TUI and web, an external diff-editor on `Edit` approval, a `prompt` hook handler type, and the agent `prompt` hook was never a "matcher kind". `zrb llm please` is a natural-language-to-shell helper, not a one-shot chat. All module paths in the old edition predate the 4.0.0 layer split (`zrb.llm.{contracts,capabilities,engine,orchestration,presentation}`, ADR-0144).

---

## Table of Contents

1. [Distribution & Surfaces](#1-distribution--surfaces)
2. [CLI & Headless Mode](#2-cli--headless-mode)
3. [Interactive Terminal](#3-interactive-terminal)
4. [Slash Commands & Custom Commands](#4-slash-commands--custom-commands)
5. [Project Instructions](#5-project-instructions)
6. [Persistent Memory](#6-persistent-memory)
7. [Hooks](#7-hooks)
8. [MCP & Connectors](#8-mcp--connectors)
9. [Subagents & Delegation](#9-subagents--delegation)
10. [Teams, Workflows & Cross-Session Messaging](#10-teams-workflows--cross-session-messaging)
11. [Skills](#11-skills)
12. [Plugins, Marketplace & Mods](#12-plugins-marketplace--mods)
13. [Permission Modes & Rules](#13-permission-modes--rules)
14. [Auto Mode vs the Shell Judge](#14-auto-mode-vs-the-shell-judge)
15. [Settings & Configuration](#15-settings--configuration)
16. [Built-in Tools](#16-built-in-tools)
17. [Deferred Tool Loading](#17-deferred-tool-loading)
18. [IDE Integration](#18-ide-integration)
19. [Checkpointing, Rewind & Sessions](#19-checkpointing-rewind--sessions)
20. [Web UI, HTTP API & SDK](#20-web-ui-http-api--sdk)
21. [Artifacts & Docs](#21-artifacts--docs)
22. [Design & Data Visualization](#22-design--data-visualization)
23. [Code Review & Security Tooling](#23-code-review--security-tooling)
24. [GitHub, CI & PR Automation](#24-github-ci--pr-automation)
25. [Sandboxing](#25-sandboxing)
26. [Remote Control, Cloud & Channels](#26-remote-control-cloud--channels)
27. [Scheduling, Loops & Goals](#27-scheduling-loops--goals)
28. [Worktree Isolation](#28-worktree-isolation)
29. [Usage, Cost & Rate Limiting](#29-usage-cost--rate-limiting)
30. [Platform Support](#30-platform-support)
31. [LSP & Code Intelligence](#31-lsp--code-intelligence)
32. [Compaction, Context & Prompt Caching](#32-compaction-context--prompt-caching)
33. [Prompt Composition & Output Styles](#33-prompt-composition--output-styles)
34. [Voice, Speech & Embodiment](#34-voice-speech--embodiment)
35. [Multimodal & Attachments](#35-multimodal--attachments)
36. [Provider Coverage & Resilience](#36-provider-coverage--resilience)
37. [Todos, Tasks & Background Work](#37-todos-tasks--background-work)
38. [Browser & Computer Use](#38-browser--computer-use)
39. [Task Automation Framework](#39-task-automation-framework)
40. [Editor Features (Vim, Diff)](#40-editor-features-vim-diff)
41. [Feedback, Telemetry & Onboarding](#41-feedback-telemetry--onboarding)
42. [Summary & Roadmap](#42-summary--roadmap)

---

## 1. Distribution & Surfaces

### Claude Code

A managed product with many first-party surfaces: the terminal CLI; a desktop app (macOS, Windows, Linux, WSL) with a Code tab; the web app at `claude.ai/code` running cloud sessions; VS Code and JetBrains extensions; iOS/Android apps (`/mobile`); Claude Tag (`@Claude` in Slack channels, org-governed); Claude in Chrome; GitHub Actions / GitLab CI; and self-hosted environments and runners (`claude self-hosted-runner`). Sessions run locally, in Anthropic's cloud or on a self-hosted pool, and move between them (`--cloud`, `/teleport`, Remote Control). Requires a claude.ai login or a provider account (Anthropic API, Bedrock, Vertex, Foundry, Claude Platform on AWS).

### Zrb

Two first-party surfaces: the terminal TUI (`prompt_toolkit`, `llm/presentation/ui/default/`) and a self-hosted web UI (`zrb server start`) with an HTTP/SSE chat API (`runner/chat/`). Distributed through PyPI with provider extras, `install.sh`, `install.ps1` and a Docker image (`stalchmst/zrb`); runs anywhere Python 3.11–3.14 runs, including Termux.

Beyond those two, Zrb is a **pluggable UI framework** rather than a fixed product: `SimpleUI` → `EventDrivenUI` → `BaseUI` let a project put the agent behind Telegram, Discord or anything else (runnable `examples/chat-telegram/`, `chat-sse/`, `chat-minimal-ui/`), `MultiUI` fans one conversation across several of them at once, and **chat triggers** turn any async source into user turns. 🔵 A **face-server page** (3.40–4.2, `LLM_FACE_SERVER_URL`) lets a browser page — typically a phone — carry the microphone, speaker, camera and a typed-input box. No account, no subscription, no telemetry.

**Status**: 🟡 **Partially supported**

**Difference that matters**: still the root fork in the road. Claude Code's surfaces are products the vendor operates and connects (start on a phone, finish in the terminal). Zrb's are code the user runs and can re-skin; its surfaces are *libraries* for building surfaces. Zrb will not match desktop/IDE/Slack/mobile/cloud without becoming a hosted service; Claude Code cannot be `pip install`-ed into an air-gapped network with a local model.

---

## 2. CLI & Headless Mode

### Claude Code

Roughly 80 flags plus a subcommand tree: `-p/--print`, `--output-format text|json|stream-json`, `--input-format`, `--json-schema`, `--max-turns`, `--max-budget-usd`, `--bare`, `--permission-mode`, `--permission-prompt-tool`, `--allowedTools`/`--disallowedTools`/`--tools`, `-c`/`-r`/`--fork-session`/`--session-id`/`-n`, `-w/--worktree`, `--bg`, `--cloud`, `--remote-control`, `--channels`, `--effort`, `--model`, `--fallback-model`, `--advisor`, `--agent(s)`, `--plugin-dir`, `--settings`, `--setting-sources`, `--mcp-config`, `--strict-mcp-config`, `--system-prompt(-file)`, `--append-system-prompt(-file)`, `--add-dir`, `--from-pr`, `--include-hook-events`. Subcommands: `mcp`, `plugin`, `auth`, `agents`, `attach`, `logs`, `daemon`, `doctor`, `import`, `remote-control`, `ultrareview`, `auto-mode`, `gateway`, `purge`, `update`.

### Zrb

`zrb llm chat` (also top-level `zrb chat`) now has **14 inputs**, each auto-derived into a flag: `--message` (falls back to piped stdin), `--model`, `--session`, `--yolo` (bool or a tool list such as `Write,Edit`), `--attach`, `--interactive`, `--sandbox`, `--voice`, `--volume`, `--thinking`, `--profile`, `--memory`, `--finish-nudge`, `--judge` (`on|off|auto-approve`). The last seven (3.41.0) write into `CFG` before the session starts (`builtin/llm/chat_flags.py`). Headless use is `zrb chat --message … --interactive false` or a pipe. `zrb please` is a different tool — natural language to a single shell command, copied to the clipboard.

The wider CLI is the whole task tree: `util` (encode/hash/jwt/json/`cron`…), `http`, `git` (`changelog generate`, `subtree`, branch pruning), `llm`, `python`, `todo`, `shell`, `setup`, `searxng`, `config explain`, `memory migrate`, `remote run|check`, `server`. Unknown flags error.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb's flags are *generated* from task inputs, so the interactive knobs are covered and the scripting knobs are not. Missing for headless/CI use: `--max-turns` (engine has `LLM_MAX_REQUEST_PER_RUN`, env-only), `--system-prompt`/`--append-system-prompt`, `--continue`/`--resume` by recency, structured `--output-format json|stream-json`, `--json-schema`, `--permission-mode`, `--allowed-tools`/`--disallowed-tools` (only `--yolo <tools>`), `--add-dir`, `--max-budget-usd`, and `zrb mcp …`.

**Effort to close**: **Low** (1 week) — each is an `Input` plus a passthrough to machinery that exists; `stream-json` reuses the SSE event shape.

---

## 3. Interactive Terminal

### Claude Code

Classic or full-screen renderer (`/tui`), `~/.claude/keybindings.json` with ~30 contexts and chords (`/keybindings`), vim editor mode via `/config`, Shift+Tab mode cycling, Esc-Esc rewind, Ctrl+T todo list, Ctrl+O transcript, Ctrl+R history, Ctrl+B background, Ctrl+G external editor, message queueing, Meta+P/O/T model/fast/thinking, configurable status line (`/statusline`), themes (`/theme`, custom and plugin themes), `/focus`, `/btw`, `/recap`, prompt suggestions.

### Zrb

`prompt_toolkit` application with streaming, collapsible thinking/text blocks (Ctrl+O), markdown with table rules, Mermaid rendered as Unicode art (`termaid`), docked panels (3.29.0), a status bar (working timer, running tools, sandbox/judge badges, the hook holding the turn, goal badge `🎯 2/3`), and `ZRB_THEME`. Shift+Tab cycles `normal → accept_edits → plan` (Tab on Termux). 🔵 **Mid-turn steering**: queued messages are read at checkpoints, Up recalls a queued message, Ctrl+X drops it, **Ctrl+G injects it into the running turn** (or moves a running shell/delegation aside). 🔵 **Sub-agent picker**: Down on empty input lists live sub-agents; the pane switches to that sub-agent's transcript and typed messages go to it. `/btw` side-question panel, `@` file completion, `@agent` mention, argument completion for `/set`, `/load`, `/usage` and others, pasted file paths become attachments, Up recalls messages across sessions.

**Status**: 🟡 **Partially supported**

**Difference that matters**: the loop is at parity, and Zrb's steering and sub-agent picker are richer than anything Claude Code exposes in a single session. Gaps: a user-editable keybinding file, vim mode, a configurable status line, Esc-Esc rewind and an external-editor key for the prompt.

**Effort to close**: **Medium** (2–3 weeks) — a keybindings JSON layer over the existing binding table (1 wk), `prompt_toolkit` vi mode (≤1 wk), a status-line template knob (2–3 d).

---

## 4. Slash Commands & Custom Commands

### Claude Code

~100 commands, now unified with skills (legacy `.claude/commands/*.md` still read). Built-ins include `/plan`, `/model`, `/effort`, `/fast`, `/permissions`, `/mcp`, `/memory`, `/hooks`, `/agents`, `/tasks`, `/workflows`, `/rewind`, `/branch`, `/fork`, `/subtask`, `/resume`, `/clear`, `/compact`, `/context`, `/usage` (`/cost`, `/stats`), `/export`, `/copy`, `/share`, `/voice`, `/output-style`, `/sandbox`, `/remote-control`, `/teleport`, `/schedule`, `/goal`, `/advisor`, `/init`, `/doctor`, `/changelog`, `/restart`, plus bundled skills (`/code-review`, `/simplify`, `/security-review`, `/ship`, `/steward`, `/loop`, `/design`, `/dataviz`, `/fewer-permission-prompts`, `/skill-doctor`, `/eval-builder`, …). Custom commands support `$ARGUMENTS`/`$N`/`$name`, `@file`, `` !`cmd` `` and frontmatter.

### Zrb

**21 command families** in `config/mixins/llm_ui_commands.py`, each a comma-list env knob (so the whole vocabulary is rebindable and white-labelable), plus 5 in feature mixins:

| Family | Default aliases |
| --- | --- |
| summarize | `/compress`, `/compact` |
| attach | `/attach` |
| exit | `/q`, `:q`, `/bye`, `/quit`, `/exit` |
| info | `/info`, `/help` |
| save / load | `/save` — `/load`, `/resume` |
| rewind | `/rewind` |
| yolo · sandbox · judge | `/yolo` · `/sandbox` · `/judge` |
| redirect · exec | `>`, `/redirect` · `!`, `/exec` |
| model · set | `/model` · `/set` |
| btw · plan · copy | `/btw` · `/plan` · `/copy` |
| usage · goal · todo · volume | `/usage` · `/goal` · `/todo` · `/volume` |
| dictation · hands-free | `/voice`, `/v` · `/handsfree` |
| camera · screenshot · speech | `/photo`, `/p` · `/screenshot`, `/ss` · `/speech` |

Custom commands come from user-invocable skills and programmatic `CustomCommand`/`ActionCommand` objects (`orchestration/custom_command/`), with `$ARGUMENTS`, `$1`, `$name`, `${name:-default}` substitution and `@path` expansion; `ActionCommand` runs Python without an LLM turn (3.9.0). Per ADR-0093 an unavailable command explains why rather than leaking its text to the model.

**Status**: 🟡 **Partially supported**

**Difference that matters**: `/cost` is now covered by `/usage` and `/config` largely by `/set`. Still missing: `/clear`, `/context`, `/permissions`, `/export`, `/status`, `/mcp`, `/hooks`, `/agents`, `/diff`, `/fork`/`/branch`, `/doctor`; no loader for `.claude/commands/*.md`; no `` !`cmd` `` injection.

**Effort to close**: **Low** (1–1.5 weeks) — handlers over existing machinery, plus a small markdown-command loader that reuses the skill command factory.

---

## 5. Project Instructions

### Claude Code

`CLAUDE.md` (or `AGENTS.md`) at managed, user, project and directory scope; `@import` of other files; `CLAUDE.local.md` for personal uncommitted notes; `.claude/rules/` with `paths`-scoped rule files; `claudeMdExcludes`; `/memory` to edit; `/init` to generate.

### Zrb

`AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and `README.md` are found by an upward walk (`capabilities/prompt/claude.py`). Since 3.32.0 the instruction files are **inlined** into a "Workspace Instructions" block, most specific first, within a 24 000-byte budget (`LLM_PROJECT_INSTRUCTIONS_MAX_BYTES`); README-type files are listed under "Documentation Files Found"; home-level files go under "User-Level Guidance" as cross-project preferences. A file that is only `@path` pointers (e.g. `CLAUDE.md` → `@AGENTS.md`) is recognized and skipped when its target is already inlined. Symlinked and hard-linked instruction files are refused. The built-in `init` skill generates an `AGENTS.md`.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb treats instruction files as an *attack surface* — link refusal, a byte budget, and since 4.9.0 general `@path` expansion is deliberately neutralized. Claude Code treats them as a *composition language* — imports, local overrides, path-scoped rules. Gaps: `CLAUDE.local.md`, `.claude/rules/` with `paths`, and a safe `@import` (bounded, inside-repo only).

**Effort to close**: **Low** (3–5 days).

---

## 6. Persistent Memory

### Claude Code

Auto memory: a per-repository directory (shared across worktrees) of one-fact markdown files with typed frontmatter (`user`/`feedback`/`project`/`reference`), `[[wikilink]]` cross-references and a `MEMORY.md` index loaded each session; relevant memories surface as system reminders. Toggled by `autoMemoryEnabled`; directory by `autoMemoryDirectory`; edited with `/memory`.

### Zrb

The 3.0-era journal is **gone** (removed 3.33.0, ADR-0138), replaced by a memory store in `llm/contracts/memory/`:

- **Tools**: `SearchMemory`, `Remember`, `Forget` (auto-approved).
- **Layout**: `facts/<id>.md` (one ≤160-char claim per subject; kinds `fact` and `loop` — an open loop), `diary/<date>.md`, `week/`, `log/`, and a rendered `core.md` capped at `LLM_MEMORY_CORE_MAX_CHARS` (4 000; an overflowing write is refused). Retired claims keep a reason (`wrong`/`stale`/`done`). Text with prompt-injection markers is refused.
- **Storage**: one per-user store (`~/.zrb/llm-notes/memory-v1`), owner-only permissions, git-backed (`LLM_MEMORY_GIT_ENABLED`).
- **Built-in hooks**: `memory_reviewer` (Stop: a small model writes what the turn taught), `memory_recall` (UserPromptSubmit: lexical recall injected as context, no model call), `memory_week` (weekly one-sentence note).
- **On by default** (`LLM_MEMORY_ENABLED=on`, `--memory` per run); `/usage` reports memory stats; `zrb memory migrate` converts old notes.

**Status**: ✅ **Fully supported** (different shape)

**Difference that matters**: Claude Code's memory is written by the main model following an instruction, per repository. Zrb's is written by a dedicated **reviewer hook** after each turn, is per *user* across projects, has a bounded core plus diary/week tiers and explicit retirement reasons, and recall costs no model call. Claude Code's per-repo scoping and `MEMORY.md` index are simpler to inspect; Zrb's is more disciplined about size and staleness but has no per-project partition.

**Effort to close**: **Low** (3–5 days) for an optional per-project scope tag on facts.

---

## 7. Hooks

### Claude Code

~35 events: `SessionStart`, `Setup`, `SessionEnd`, `UserPromptSubmit`, `UserPromptExpansion`, `Stop`, `StopFailure`, `Interrupt`, `PreToolUse`, `PermissionRequest`, `PermissionDenied`, `PostToolUse`, `PostToolUseFailure`, `PostToolBatch`, `PreSkillShellCommand`, `MessageDisplay`, `SubagentStart`, `SubagentStop`, `TaskCreated`, `TaskCompleted`, `TeammateIdle`, `InstructionsLoaded`, `ConfigChange`, `CwdChanged`, `DirectoryAdded`, `FileChanged`, `WorktreeCreate`, `WorktreeRemove`, `PreCompact`, `PostCompact`, `PreModelSwitch`, `PostModelSwitch`, `Elicitation`, `ElicitationResult`, `Notification`. Handler types: `command`, `http`, `mcp_tool`, `prompt`, `agent` (experimental). Modifiers: `if` (a permission rule), `once`, `async`, `asyncRewake`, `statusMessage`, `timeout`, `onFailure`. Decision JSON with `permissionDecision`, `updatedInput`, `additionalContext`, `retry`. Admin controls: `allowManagedHooksOnly`, `allowedHttpHookUrls`.

### Zrb

**18 events** (`capabilities/hook/contracts/types.py`): `SessionStart`, `UserPromptSubmit`, `PreCommand`, `PostCommand`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `PermissionRequest`, `PermissionResolved` (3.29.0), `Notification`, `Stop`, `StopFailure`, `PreCompact`, `PostCompact`, `SessionEnd`, `SubagentStart`, `SubagentStop`, `Emotion` (3.22.0).

**Three handler types**: `command` (Claude-compatible JSON stdin, so `.claude/settings.json` command hooks are drop-in), `prompt` (`PromptHookConfig`: template, system prompt, model, temperature) and 🔵 `agent` — a full LLM agent with `tools`, `auto_approve`, `render_policy`, `output_type`, `read_paths` (a sandbox read allow-list, 4.11.0). Matcher operators `equals`, `not_equals`, `contains`, `regex`, `glob`, `starts_with`, `ends_with` (each with `case_sensitive`); Claude-format `matcher` strings are mapped to per-event fields. Config: `async`, `enabled`, `timeout`, `env`, `priority`; `add_hook(…, index=)` slot placement (4.6.0); `updatedInput` replaces the tool input (4.2.0). Sources: built-in plugin, plugin dirs, `~/.claude`/`~/.zrb`, project dirs, `settings(.local).json`, and skill frontmatter `hooks:`. Built-in hooks: memory reviewer/recall/week and the finish-nudge Stop judge.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Claude Code now has every event Zrb used to have exclusively, plus ~20 more (config, cwd, file, worktree, task, model-switch, elicitation). Zrb keeps `PreCommand`/`PostCommand`, `PermissionResolved` and `Emotion`, and its agent hooks are production-grade (they run the memory reviewer and finish gate by default). Missing: `http` and `mcp_tool` handlers, `if`/`once`/`statusMessage`/`asyncRewake`, worktree/task/cwd/file/config/model-switch events.

**Effort to close**: **Low–Medium** (1–2 weeks) — `http` handler (2 d), modifiers (2–3 d), the events whose triggers already exist in Zrb (worktree, model switch, cwd, config via `/set`) (3–5 d).

---

## 8. MCP & Connectors

### Claude Code

Full MCP client: HTTP (recommended), stdio, SSE (deprecated, auto-fallback), WebSocket. Scopes local/project/user/plugin/claude.ai with precedence; OAuth (`/mcp`, `claude mcp login`); resources via `@` mentions and resource tools; prompts as commands; `list_changed`; MCP tasks; long calls auto-backgrounded; managed allow/deny lists. First-party connectors (Docs, Notion, Linear, Asana, Atlassian, Figma, Canva, Box, HubSpot, Intercom, monday.com) added with `claude mcp add --web`.

### Zrb

`capabilities/tool/mcp.py` reads `mcp-config.json` files (Claude's `mcpServers` format) from home down to the cwd, merges them and expands `${VAR}`/`${VAR:-default}`. Transports: **stdio** and **URL** — the latter via FastMCP, giving Streamable HTTP or SSE for `/sse` URLs. A `prefix` key namespaces tool names (3.20.0). 🔵 **Config provenance**: a config file that appears or changes after first load is refused until restart (3.10.0), and editing it from the agent is a hard ask (4.0.0). Every toolset is deferred; results are capped against a token budget and framed as untrusted data; a `purpose` argument is injected into every MCP tool schema and stripped before forwarding.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb is stricter about what MCP config it trusts and what MCP output it lets into context. It lacks OAuth and custom headers, WebSocket, resources, prompts-as-commands, MCP tasks, a `zrb mcp add/list/remove` CLI, an `/mcp` view, and any connector catalogue.

**Effort to close**: **Medium** (2–3 weeks) — headers + OAuth (1 wk), resources + prompts (1 wk), CLI + `/mcp` (2–3 d).

---

## 9. Subagents & Delegation

### Claude Code

`Agent` tool with definitions in `.claude/agents/*.md`: `name`, `description`, `tools`, `disallowedTools`, `model`, `permissionMode`, `maxTurns`, `skills`, `mcpServers`, `hooks`, `memory`, `background`, `effort`, `isolation: worktree`, `color`, `initialPrompt`, `omitClaudeMd`. Built-in types (Explore, Plan, general-purpose, claude-code-guide, web-fetch, statusline-setup). Fork mode (inherits context) on by default; custom sub-agents run in the background by default; Ctrl+B backgrounds a foreground run; `/subtask`; `SendMessage` resumes a stopped sub-agent; nesting depth 3, 20 concurrent; `/agents` UI.

### Zrb

`SubAgentManager` loads `*.agent.md`, `AGENT.md`, plain `.md` inside `agents/` (Claude layout), and Python `AGENT.py`/`*.agent.py` exporting a definition, a pydantic-ai `Agent` or a factory. Parsed frontmatter: `name`, `description`, `model`, `tools`, `disallowedTools`, `inherit_sections`. Built-ins: `generalist`, `code-reviewer`, `researcher`.

- **`DelegateToAgent`** — one tool for sync and background (`background=True`) and parallel fan-out (`tasks=[…]`, capped by `LLM_MAX_PARALLEL_DELEGATIONS`), with a structured brief (`deliverable`, `task`, `non_goals`, `additional_context`). 🔵 Each fan-out task may set **`isolate_worktree`**; a clean worktree is removed, a dirty one kept and reported.
- **`GetDelegationResult`**, **`SearchAgent`** (roster beyond `LLM_MAX_AGENTS_IN_ROSTER`).
- **`SendMessageToSubagent`** / **`SendMessageToParent`** (3.16.0) — two-way, steered into a live run or queued; the user can also address a sub-agent directly from the TUI picker. A send-now key moves a running sync delegation to the background (3.29.0).
- Sub-agents inherit permission policy, sandbox and approval channel through ContextVars; delegate tools are stripped so they cannot recurse; history persisted and pruned.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb's delegation mechanics — policy/sandbox inheritance, structured briefs, per-task worktree isolation, two-way messaging, user-addressable sub-agents — match or exceed Claude Code's. The gap is *definition expressiveness*: no `isolation`, `permissionMode`, `maxTurns`, `skills`, `mcpServers`, `hooks`, `memory`, `background` or `effort` in frontmatter, no fork-with-full-context type, no nesting, and no `/agents` UI.

**Effort to close**: **Medium** (2 weeks) — map the missing frontmatter keys onto existing per-call options (1 wk), a fork type (3 d), `/agents` (2 d).

---

## 10. Teams, Workflows & Cross-Session Messaging

### Claude Code

Three layers above single delegation. **Workflows**: the `Workflow` tool runs a JavaScript script (`agent()`, `parallel()`, `pipeline()`, `phase()`, schemas, `resumeFromRunId`) in the background; up to 256 concurrent agents; saved workflows in `.claude/workflows/` and plugins; `/workflows` live view; `ultracode` effort. **Agent teams** (experimental): a lead, teammates, a shared task list and mailboxes. **Agent view and cross-session messaging**: `claude agents`, background sessions, a `daemon`, `ListAgents`/`SendMessage` across local, cloud and Remote-Control sessions; Claude Projects coordinates many cloud sessions.

### Zrb

No workflow runtime, no teams, no cross-session addressing. The building blocks are stronger than at 3.0: a DAG engine, parallel fan-out with a single background handle, a live sub-agent session registry, parent↔child messaging, `MultiUI` + triggers, goals with a finish gate, and `LLMTask` so any agent is a pipeline node.

**Status**: ❌ **Not supported**

**Difference that matters**: still the largest engine gap. A Zrb pipeline is authored in Python ahead of time by a developer; a Claude Code workflow is authored by the model at request time, resumes from cached agent results, and can be saved and shipped in a plugin. Zrb's messaging is a parent–child tree inside one process; Claude Code's is a namespace across sessions and machines.

**Effort to close**: **High** (6–10 weeks) for a model-authored workflow runtime over the DAG and fan-out; **Very High** (2–3 months) for cross-session addressing.

---

## 11. Skills

### Claude Code

`SKILL.md` with frontmatter `name`, `description`, `when_to_use`, `argument-hint`, `arguments`, `disable-model-invocation`, `user-invocable`, `allowed-tools`, `disallowed-tools`, `model`, `effort`, `context: fork`, `agent`, `background`, `hooks`, `paths`, `shell`. Substitutions (`$ARGUMENTS`, `${CLAUDE_SKILL_DIR}`, `${CLAUDE_SESSION_ID}`, …), `` !`cmd` `` injection, up to six skills per message, `skillOverrides`, `/skills`, `/reload-skills`, `/skill-doctor` (context cost and usage), `claude plugin eval` (graded eval suites).

### Zrb

`capabilities/skill/manager.py` discovers `SKILL.md`, 🔵 `SKILL.py`, and flat `*.skill.md`/`*.skill.py` from built-ins, `~/.claude`/`~/.zrb`, the project walk, plugin dirs, claude.ai-synced skills (`skills/synced/<bucket>/`, 3.38.0) and extra dirs. Parsed frontmatter: `name`, `description`, `disable-model-invocation`, `user-invocable`, `argument-hint`, `allowed-tools`, 🔵 `preload` (dependency skills render first, 3.26.0), `model`, `context`, `agent`, `hooks`. `ActivateSkill`/`SearchSkill`; activated skills are **re-attached after compaction** (3.26.0); user-invocable skills become slash commands. Built-ins: five `core-*` skills and `debug`, `git-summary`, `init`, `refactor`, `research`, `review`, `skill-creator`, `testing`.

**Status**: 🟡 **Partially supported** (downgraded from ✅)

**Difference that matters**: discovery and Claude-layout compatibility are excellent. But **`allowed-tools`, `model`, `context: fork` and `agent` are parsed and then never consumed** — a Claude skill that relies on them loads in Zrb and silently runs with the wrong tools, model or context. That is a correctness gap, not just a missing feature. Also missing: `paths`, `effort`, `` !`cmd` ``, `${CLAUDE_SKILL_DIR}`-style variables, and skill-quality tooling.

**Effort to close**: **Low–Medium** (1–2 weeks) — enforce the four parsed keys (1 wk; `context: fork` reuses `DelegateToAgent`), add `paths` + `` !`cmd` `` (3 d), a `zrb llm skill lint` (2 d).

---

## 12. Plugins, Marketplace & Mods

### Claude Code

`claude plugin install|enable|disable|list|validate|configure|eval|marketplace`, `/plugin`, `/reload-plugins`; the `claude-plugins-official` marketplace; manifest `.claude-plugin/plugin.json` with `skills/`, `commands/`, `agents/`, `hooks/`, `.mcp.json`, `.lsp.json`, `monitors/`, `bin/`, `output-styles/`, `themes/`, `workflows/`, and `userConfig`. Namespaced `plugin:skill`. **Mods**: JavaScript modules that add panes, a band, a status line and themes, written with `/plugin-authoring`.

### Zrb

Consumption only, but of the real layouts: a plugin checkout, every plugin a marketplace checkout publishes (`marketplace.json` sources, path-escape-checked), and installed plugins through `installed_plugins.json` (3.38.0); the installed copy wins on conflicts. A plugin contributes **skills and agents**; hooks are read from each plugin root's `hooks.json`/`hooks/`. No `zrb plugin` command, no namespacing, no reload, no plugin MCP servers, commands, LSP servers, output styles or workflows.

Zrb's native extension unit remains `zrb_init.py`: arbitrary Python that can add tools, hooks, UIs, triggers, prompt sections, live-context providers, voice services and tasks — more powerful than a manifest, but not packaged or distributable.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Claude Code plugins are a distribution format with a marketplace and a UI extension API; Zrb reads the skills and agents out of them and leaves the rest. Users who install a Claude plugin for its MCP server, commands or hooks get part of it.

**Effort to close**: **Medium** (2–3 weeks) — plugin `.mcp.json` + `commands/` + namespacing (1 wk), `zrb plugin add|list|remove` over git (1 wk), reload (2–3 d). Mods have no meaningful analogue in a `prompt_toolkit` app beyond `zrb_init.py`.

---

## 13. Permission Modes & Rules

### Claude Code

Modes `default`, `acceptEdits`, `plan`, `auto` (now the default start mode in terminal and VS Code), `dontAsk` (deny anything that would prompt), `bypassPermissions`; Shift+Tab cycle, `--permission-mode`, `permissions.defaultMode`. Rules `Tool` / `Tool(specifier)` in allow/ask/deny lists (`Bash(git push *)`, `Edit(src/**)`, `WebFetch(domain:…)`, `mcp__server__tool`, `Workflow(name)`), at every settings scope, plus `additionalDirectories`, `/add-dir`, `/permissions` with "Recently blocked" tab, and admin locks.

### Zrb

A capability-tagged engine (`capabilities/permission/`): every tool carries `read`/`edit`/`execute`/`network`/`delegate`/`meta` (enforced by a test). `LLM_PERMISSIONS` takes `allow|ask|deny` or a `key:action` list; Python `Rule(key, action, arg_pattern=…)` adds argument globs over paths, commands, patterns, URLs and agent names, failing closed when a deny rule cannot judge. Modes on Shift+Tab: `normal → accept_edits → plan`, plus `yolo` (all or a tool list) and `custom`. Since 3.34.0 a **default-approve level** sits under user rules (memory, `ReadToolResult`, messaging, `EnterWorktree`, dry-run rename); 🔵 **hard asks** (4.0.0, ADR-0146) — a sandbox escape or an MCP-config write can never be auto-approved by anything. Documented precedence: always-approve → tool policy → permission policy → default-approve → yolo → shell judge → `PermissionRequest` hook → channel. Approval prompts show the call's `purpose`.

**Status**: 🟡 **Partially supported**

**Difference that matters**: the engines are comparable in power; Zrb's has stronger fixed floors (hard asks) and capability tags, Claude Code's has the better *surface* — a rule syntax in config files, a `dontAsk` mode for CI, and a UI to inspect blocks. Missing in Zrb: `--permission-mode`, `dontAsk`, argument patterns in the env/config string (Python only), `/permissions`, `--add-dir`.

**Effort to close**: **Low** (1 week) — parse `Tool(pattern)` in `LLM_PERMISSIONS` into the existing `Rule`, add `dontAsk` and the flag, a read-only `/permissions`.

---

## 14. Auto Mode vs the Shell Judge

### Claude Code

Auto mode puts a classifier in front of **every action**. By default it trusts the working directory and the repo's remotes; rules are prose in `autoMode.{environment,allow,soft_deny,hard_deny}` with `$defaults` splicing, read only from user/managed/flag settings (never project). `claude auto-mode defaults|config|critique|reset`, `/auto-mode-setup`, a `PermissionDenied` hook, a server-side review layer, and fail-closed behavior in `-p` (exit 1 when an action could not be checked). Recent releases extended it to hook-script edits, sandboxed Bash and browser/simulator MCP actions.

### Zrb

🔵-shaped **shell judge** (`engine/agent/shell_judge.py`, ADR-0141, 3.39–3.41): one small-model call per `Shell` command returning a structured `safe`/`caution`/`dangerous` verdict with a reason; deliberately **blind to the conversation** (sees only command, cwd, sandbox flag, dirty-file count) so a prompt injection cannot argue for itself; since 4.11 it can `Read` the script the command runs. Timeouts and over-long commands are `unknown`. `LLM_SHELL_JUDGE_ENABLED` and `…_AUTO_APPROVE_ENABLED` (both off by default), `/judge`, `--judge off|on|auto-approve`. It ranks below every explicit rule, hook `ask` and hard ask, and is documented as "not a security boundary".

**Status**: 🟡 **Partially supported** (upgraded from ❌)

**Difference that matters**: same idea, different blast radius. Claude Code's classifier is a default-on policy layer over all tools with user-written prose rules; Zrb's judge is an opt-in advisor for shell only, with a stronger anti-injection design (no conversation in its prompt). Extending it to `Write`/`Edit` outside the repo, `WebFetch` and MCP calls, plus prose allow/deny rules, would close most of the gap.

**Effort to close**: **Medium** (3–4 weeks).

---

## 15. Settings & Configuration

### Claude Code

JSON settings at managed, user, project and local scope (`~/.claude/settings.json`, `.claude/settings.json`, `.claude/settings.local.json`, managed policy), `--settings`, `--setting-sources`; ~250 top-level keys (~40 managed-only); hundreds of env vars; `/config`.

### Zrb

**407 `EnvField` knobs** across **25 config mixins** (`src/zrb/config/mixins/`), documented in `docs/configuration/`, all `ZRB_`-prefixed with a configurable prefix (white-label). Every switch is named `*_ENABLED` (3.35.0); retired names print their replacement (`config/retired.py`). `zrb config explain [keyword]` (4.8.0), `/set <NAME> <value>` live in-session (3.14.0), `zrb_init.py` for code, constructor arguments for embedders, `ZRB_INIT_STRICT` fail-fast loading.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb has more knobs and better discoverability per knob; Claude Code has *layered files* with merge rules and an enterprise-managed tier. A team cannot commit a Zrb settings file other than code (`zrb_init.py`) or a `.env` the shell loads.

**Effort to close**: **Low** (1 week) — a user/project/local JSON (or TOML) layer resolved under env vars.

---

## 16. Built-in Tools

### Claude Code

58 tools: `Read` (text, images, PDFs, notebooks), `Write`, `Edit`, `NotebookEdit`, `Glob`, `Grep`, `Bash`, `PowerShell`, `Monitor`, `WebFetch`, `WebSearch`, `Agent`, `Skill`, `Workflow`, `SendMessage`, `ListAgents`, `SubagentHandback`, `ToolSearch`, `TaskCreate/Get/List/Update/Stop`, `ScheduleWakeup`, `CronCreate/List/Delete`, `RemoteTrigger`, `EnterPlanMode`, `ExitPlanMode`, `AskUserQuestion`, `EnterWorktree`, `ExitWorktree`, `Artifact`, `PushNotification`, `LSP`, `SendFeedback`, `SendUserFile`, `ShareOnboardingGuide`, `ReportFindings`, MCP resource tools, plugin/skill catalogue tools, `EndConversation`, and more.

### Zrb

**53 tools** plus pydantic-ai's `search_tools`, registered conditionally (`engine/agent/tool_seed.py`, `orchestration/common_tools.py`, filterable by `LLM_TOOLS`):

- **Always**: `Shell`, `LS`, `Glob`, `Read`, `Write`, `Edit`, `Grep`, `RM`, `MV`, `WebSearch`, `WebFetch`, `AnalyzeFile`, `AnalyzeCode`, `TodoWrite`, `TodoRead`, `CreateGoal`, `UpdateGoal`, `ReadGoal`, `MonitorProcess`, `ActivateSkill`, `SearchSkill`, `ListZrbTasks`, `RunZrbTask`.
- **In a git repo**: `EnterWorktree`, `ExitWorktree`, `ListWorktrees`.
- **When a language server exists**: 8 `Lsp*` tools.
- **Interactive only**: `EnterPlanMode`, `ExitPlanMode`, `AskUserQuestion`.
- **Memory on (default)**: `SearchMemory`, `Remember`, `Forget`.
- **Main agent**: `DelegateToAgent`, `SearchAgent`, `GetDelegationResult`, `SendMessageToSubagent`; sub-agents get `SendMessageToParent`.
- **Opt-in**: `ReadToolResult` (spill), five `Browser*` tools, `TakeScreenshot`, `TakePhoto`.

Every acting tool takes a required `purpose` (3.37.0). `Read` shows images (3.23.0). 🔵 Lossless tool-result spill to an escape-checked store; 🔵 `RunZrbTask` makes the whole task tree callable.

**Status**: 🟡 **Partially supported**

**Difference that matters**: the coding core is at parity. Missing: `NotebookEdit` and notebook reads, PDF page ranges, `PowerShell`, model-callable scheduling (`Cron*`, `ScheduleWakeup`), `PushNotification`, `ReportFindings`, MCP resource tools. Product-surface tools (`Artifact`, `RemoteTrigger`, `ShareOnboardingGuide`) follow from §21/§26.

**Effort to close**: **Low** (1–1.5 weeks) for notebooks, PDF ranges, `Cron*` over `Scheduler`, a desktop-notification tool, and a typed findings tool.

---

## 17. Deferred Tool Loading

### Claude Code

`ToolSearch` loads deferred tools on demand; MCP tools are the main deferred set; deferred tool names are listed in a system message so the model knows what exists.

### Zrb

Deferred: `AnalyzeCode`, `LspRenameSymbol`, `LspGetWorkspaceSymbols`, `ListZrbTasks`, `RunZrbTask`, `GetDelegationResult`, `SendMessageToSubagent`, and every MCP toolset. Since 4.8–4.9 the six LSP navigation tools, `AnalyzeFile` and worktree tools are visible, and on providers without native tool search the `search_tools` description names the withheld tools (`capabilities/tool/search_tool.py`). Hook agents get their tools un-deferred. `DelegateToAgent` is deliberately eager because its schema carries the roster.

**Status**: ✅ **Fully supported**

**Difference that matters**: same mechanism; Zrb treats it as a per-provider design constraint (native tool search where the provider has it, a named catalogue where it does not).

---

## 18. IDE Integration

### Claude Code

VS Code (inline diffs, permission-mode indicator, worktree banner, hover rewind menu, voice) and JetBrains (diff viewer, selection sharing); `/ide`, `autoConnectIde`.

### Zrb

None. The editor-adjacent pieces are the LSP client (§31) and the external diff editor on `Edit` approval (§40).

**Status**: ❌ **Not supported**

**Effort to close**: **High** — an Agent Client Protocol (ACP) or LSP-style bridge reusing the HTTP chat API would be the cheapest route (4–6 weeks); a native extension per IDE is 3–4 months each.

---

## 19. Checkpointing, Rewind & Sessions

### Claude Code

A checkpoint per prompt (100 kept, ~30-day sweep); `/rewind` (`/undo`, `/checkpoint`) or Esc-Esc with restore code / conversation / both / summarize-from-here; Bash-only changes not tracked. `--continue`, `--resume`, session picker, `--fork-session`, `/rename`, `/branch`, `/fork`, `/export`, `/copy`, `/share`, `claude purge`.

### Zrb

Snapshots are git trees in a private bare store per directory (`capabilities/snapshot/`, ADR-0101), honoring `.gitignore`, covering nested repos, taken in the background — **on by default** since 3.8.0 (`LLM_REWIND_ENABLED`), self-disabling for huge or unwritable trees. Because they snapshot the working tree, 🔵 **shell-made changes are captured too**. `/rewind [index|sha]` restores files and conversation. `/save` and `/load`/`/resume` take a name (no picker); `/load` restores sub-agent sessions (3.16.0); conversation names are generated from the first message; goals and todos follow renames; 🔵 partial-run retry resumes an interrupted run.

**Status**: ✅ **Fully supported**

**Difference that matters**: Zrb's snapshot is more complete (shell edits included); Claude Code's session UX is better — a picker, `--continue`, fork/branch, Esc-Esc, summarize-from-here, `/export`.

**Effort to close**: **Low** (1 week) — picker on bare `/load`, `--continue`, `/fork`, Esc-Esc, `/export` to markdown.

---

## 20. Web UI, HTTP API & SDK

### Claude Code

`claude.ai/code` (cloud), Remote Control from web/mobile into a local session, `claude gateway` (self-hosted SSO/policy gateway for cloud providers), and the **Agent SDK** (Python `claude-agent-sdk`, TypeScript `@anthropic-ai/claude-agent-sdk`) with the built-in tools, hooks, permissions, sessions and checkpointing. Headless `-p` with `stream-json` in/out.

### Zrb

🔵 `zrb server start` serves a task UI (`/ui/...`), a chat page (`/ui/chat`, with Mermaid and KaTeX) and APIs: login/logout/refresh-token, task inputs and sessions, and a chat API — `POST/GET /api/v1/chat/sessions`, `GET/POST/DELETE …/messages`, `POST …/attachments`, `GET …/approval`, `GET …/streaming` (SSE), `GET …/status`, with browser-side tool approval through `HTTPChatApprovalChannel`. Since 3.1.0 a non-loopback bind is **refused** unless auth is on with a strong password and secret (ADR-0087). The Python package itself is the SDK: `LLMTask`, `LLMChatTask`, UI base classes, approval channels, hooks and tools are public API pinned by a snapshot test.

**Status**: 🔵 **Zrb advantage** on self-hosting; ✅ on SDK

**Difference that matters**: Zrb gives you a server you run; Claude Code gives you a service you log into plus an SDK. Each lacks the other's shape.

---

## 21. Artifacts & Docs

### Claude Code

`Artifact` publishes HTML or markdown to a private claude.ai URL, versioned, shareable to org/folder/public with editor roles; templates for Design, Slides, Docs, Sheets, Whiteboards, Motion and Data; page databases (`db_*`), assets, comments that can be routed back to Claude with auto-reply; connector-backed pages that call MCP connectors per viewer; Claude Docs as a collaborative document connector. `/artifacts`, `Ctrl+]`.

### Zrb

None. The closest pieces are the web server (which could host pages) and the face-server page protocol (which is a device channel, not a publishing surface).

**Status**: ❌ **Not supported**

**Difference that matters**: a hosting and identity gap, not an engine gap. A self-hosted equivalent — versioned pages served from `zrb server`, a SQLite page store, comments relayed as chat triggers — is buildable, but sharing beyond the host requires the user to expose the server.

**Effort to close**: **High** (6–8 weeks) for local artifacts with versions, a page DB and comment relay.

---

## 22. Design & Data Visualization

### Claude Code

`/design` drafts artboards on a Claude Design canvas published as an artifact (PNG/PDF export); `/design-sync` publishes a repo's React design system; `/slides`, `/whiteboard`, `/motion`; the `dataviz` skill with a validated palette, validator script, mark specs and interaction rules.

### Zrb

`core-design` is a **software-architecture** methodology (constraints → explore → decide → specify → plan), not visual design. `core-diagram` covers Mermaid class/ER/state/sequence/chart diagrams, and 🔵 those diagrams **render** — as Unicode art in the terminal (`util/cli/mermaid_diagram.py`, `termaid`) and natively in the web chat, alongside KaTeX math.

**Status**: 🟡 **Partially supported** (diagrams); ❌ (visual design, dataviz)

**Effort to close**: **Low** (3–5 days) for a dataviz skill; a canvas depends on §21.

---

## 23. Code Review & Security Tooling

### Claude Code

`/code-review [low…max|ultra] [--fix] [--comment] [--max-findings]` (ultra = multi-agent cloud review), `claude ultrareview --post`, `ReportFindings` typed output, `/security-review`, `/simplify` (four parallel quality agents), automatic GitHub Code Review with `REVIEW.md`, `/eval-builder` to tune review against past bugs.

### Zrb

The `review` skill (user-invocable only; correctness, OWASP Top 10, quality; `git diff HEAD` by default; large diffs go to the `code-reviewer` agent) with a fixed markdown report — summary, strengths, findings with severity and `file:line`, verdict. The repo's own CI runs a `review-code → submit-comment` DAG that posts the report as a single PR comment. Runtime safety aids (shell judge) are separate.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb's review is a good prompt; Claude Code's is a product with effort levels, structured findings, inline comments, `--fix`, and a review service. Missing: typed findings, effort levels, inline PR comments, `--fix`, a security-review skill and a simplify skill.

**Effort to close**: **Low–Medium** (1–2 weeks) — a `ReportFindings`-style tool + `--fix`/`--comment` over `gh`/`glab` (1 wk), two skills (2–3 d), effort levels via fan-out (3 d).

---

## 24. GitHub, CI & PR Automation

### Claude Code

GitHub Actions and GitLab CI integrations; the Claude GitHub App (`/install-github-app`, `@claude` mentions); automatic Code Review on PR events; **Claude Approvals** (`.claude/approvals.yml`, custom classifiers, a PR check that can comment or approve); `/ship` (commit, push, open PR, review, watch until merged), `/steward` (watch only), `/autofix-pr` (cloud session fixes CI and review feedback).

### Zrb

`docs/advanced-topics/ci-cd.md` gives copy-paste templates for GitHub Actions, GitLab CI/CD and Bitbucket Pipelines over the `stalchmst/zrb` image; the repo ships a reusable `_zrb.yml` workflow (digest-pinned image, command passed by env) and a hardened `pull_request_target` review workflow (never checks out the head, enforced by a test). `gh`/`glab` are detected in the system context; there is no GitHub API code in the package beyond the review example.

**Status**: 🟡 **Partially supported** (upgraded from ❌)

**Difference that matters**: Zrb runs *in* CI; Claude Code also runs *around* the PR — watching checks, answering review comments, approving by policy. A Zrb `/ship`-like loop is feasible today (DAG + background wake + `gh`), but not packaged.

**Effort to close**: **Medium** (2–3 weeks) — a packaged review Action (3 d), a `ship` skill + task that commits, opens a PR and polls checks/comments with background wake (1.5–2 wk). An approvals service is out of scope.

---

## 25. Sandboxing

### Claude Code

OS sandbox for `Bash`, `PowerShell` and `Monitor` on macOS, Linux and WSL2 (bubblewrap + socat on Linux): writes limited to the working directory and temp, **network limited to allowed domains** with prompts for others (`sandbox.network.allowedDomains`), credential paths unreadable by default, `excludedCommands`, `/sandbox` modes. Read/Edit/Write are governed by permission rules, not the sandbox.

### Zrb

`capabilities/sandbox/`: an FS policy applied to Zrb's own file tools (including `Grep`/`AnalyzeCode` per file, `(st_dev, st_ino)` containment) **and** an OS sandbox for `Shell` — bwrap on Linux (with `--unshare-pid` and private `/proc` since 4.0.0) and seatbelt on macOS. A default credential deny-read list (`~/.ssh`, `~/.aws`, `~/.kube`, `~/.config/gh`, keychains, …). `/sandbox on|off` per session (3.40.0), `LLM_SANDBOX_FALLBACK=warn|deny` elsewhere. Escaping (`run_sandboxed: false`) is a hard ask. Hook agents get a read allow-list (4.11.0). Egress hardening exists for `WebFetch` (http/https only, every redirect re-validated, loopback/metadata blocked) and for the browser (a validating CONNECT proxy) — **but shell network is unfiltered**, as documented.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb sandboxes *more* tools (its file tools obey the same policy) and has harder escape rules; Claude Code filters *network* for shell. Network is the remaining gap, and the browser's CONNECT proxy is most of the mechanism already.

**Effort to close**: **Medium** (2 weeks) — `--unshare-net` + reuse the CONNECT proxy as an allowlisting egress for the shell; seatbelt network rules on macOS.

---

## 26. Remote Control, Cloud & Channels

### Claude Code

Remote Control (`/rc`, `claude remote-control`) drives a local session from web or mobile; cloud sessions on Anthropic or self-hosted infrastructure; `/teleport`; **Channels** (research preview): an MCP server pushes events into a running session — official Telegram, Discord and iMessage channels, sender allowlists, managed enablement.

### Zrb

`MultiUI` fans one session across backends with first-response-wins input; `MultiplexApprovalChannel` races approvals correctly (a failing UI never approves, 3.13.0); the HTTP chat API (§20); chat triggers turn any async source into turns (with attachments and approval replies). Telegram/Discord/SSE live as runnable examples rather than shipped channels. 🔵 The face-server page protocol (`AnyPageTransport`, ADR-0148) carries mic, speaker, camera and typed text from a phone; typed text becomes turns but never approvals. `zrb remote` is unrelated — SSH fleet execution (§39).

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb's channel *mechanics* (triggers, multiplexed UIs and approvals) predate and match Claude Code Channels; what is missing is packaging — shipped channel implementations, a declarative channel contract, sender allowlists — and anything cloud.

**Effort to close**: **Medium** (2–3 weeks) — promote the Telegram/Discord examples to opt-in built-ins with allowlists, and a WebSocket remote-control endpoint over the chat API. Cloud sessions are infrastructure, not code.

---

## 27. Scheduling, Loops & Goals

### Claude Code

`/loop [interval] [prompt]` (fixed or self-paced via `ScheduleWakeup`, `.claude/loop.md`), `CronCreate/List/Delete` (session cron, 30-day expiry), `/schedule` cloud routines, desktop scheduled tasks, and `/goal <condition>` — a small model judges the condition after each turn and keeps going until met.

### Zrb

`Scheduler` (a cron trigger in the DAG engine, `task/scheduler.py`, `zrb util cron parse`), not model-callable. Loop-adjacent mechanisms: **background wake** (3.31.0) — a finished background shell wakes its session, bounded by `LLM_BACKGROUND_WAKE_MAX_CONSECUTIVE`; and **goals** (4.9–4.10) — `CreateGoal`/`UpdateGoal`/`ReadGoal` set a per-session completion contract with rounds, the finish-nudge Stop judge (on by default, verdicts `done`/`unfinished`/`not-mine`) holds the turn to it, `/goal` shows it, and it follows `/save` and renames.

**Status**: 🟡 **Partially supported**

**Difference that matters**: goals are at parity (Zrb's is a tool-managed contract the model writes; Claude Code's is a user-stated condition). Timers are not: Zrb has no model-callable cron, no `/loop`, no self-paced wakeup, and nothing cloud-side.

**Effort to close**: **Low** (1 week) — `Cron*` tools + `/loop` over `Scheduler`, delivering ticks through the same queue background wake uses.

---

## 28. Worktree Isolation

### Claude Code

`--worktree/-w` (`.claude/worktrees/<name>`, branch `worktree-<name>`, from a PR with `#1234`), `--tmux`, `EnterWorktree`/`ExitWorktree`, `isolation: worktree` on agent definitions, `.worktreeinclude`, `WorktreeCreate`/`WorktreeRemove` hooks (also replace git for other VCSs), `/batch` running 5–30 units each in its own worktree.

### Zrb

`EnterWorktree` (resumes an existing worktree, auto-approved), `ExitWorktree`, `ListWorktrees`, all visible in any git repo; worktrees live **outside** the checkout under `LLM_WORKTREE_DIR` (`~/.zrb/wt/<repo>-<digest>/`, 3.32.0), which the sandbox adds to writable roots; reads inside the active worktree are auto-approved; the live context lists the repo's worktrees. Fan-out tasks take `isolate_worktree` (clean ones auto-removed, dirty ones kept and reported); `zrb git` branch pruning also removes merged branches' worktrees.

**Status**: 🟡 **Partially supported**

**Difference that matters**: the mechanics are at parity and Zrb's fan-out isolation is effectively `/batch` without the name. Missing: `isolation:` on agent definitions, a `--worktree` launch flag (incl. from a PR), `.worktreeinclude`, and worktree hook events.

**Effort to close**: **Low** (1 week).

---

## 29. Usage, Cost & Rate Limiting

### Claude Code

`/usage` (`/cost`, `/stats`): session cost, plan limits, activity; `/context`; `/insights`; usage credits; `--max-budget-usd`; `/fast` and `/effort`; prompt-cache TTL settings; OpenTelemetry cost metrics.

### Zrb

🔵 `/usage [session|today|week|all]` (3.26.0+): per-model runs, input/output/cache-read tokens and **cost**, prompt-cache share, per-tool usage, per-component rows (main, sub-agent, summarizer, shell judge, hooks — named since 4.12.0 — web fetch, dictation), compaction cost (ADR-0127), memory stats and the cost of resuming. Local JSONL logs per run and per request (`~/.zrb/llm-usage/`), with no prompt text. Cost comes from the provider/pydantic-ai pricing; unpriced runs show `—`. Rate limiting the caller controls: req/min, tok/min, tok/request, `Retry-After`-aware backoff, `LLM_MAX_REQUEST_PER_RUN` (300), per-request pacing (4.2.0), and a round meter that tells the model what its rounds cost (4.13.0).

**Status**: ✅ **Fully supported** (upgraded from 🟡)

**Difference that matters**: Zrb's usage view is more granular (per component, per hook, compaction and resume cost) and entirely local. Missing: a user-editable price map for providers pydantic-ai cannot price, a budget cap, and a `/context` breakdown.

**Effort to close**: **Low** (3–5 days).

---

## 30. Platform Support

### Claude Code

macOS, Linux, Windows native (PowerShell tool), WSL/WSL2; desktop on all four; iOS/Android; computer use on macOS.

### Zrb

Python 3.11.5–3.14 on macOS, Linux and Windows, all three in CI (`test.yml`), `install.sh`/`install.ps1`, Docker image, 🔵 Termux with adaptive keybindings, a Termux camera backend and Termux speech. The OS sandbox falls back to `warn`/`deny` on Windows.

**Status**: ✅ **Fully supported**

**Difference that matters**: no mobile or desktop app, but Zrb runs *on* the phone (Termux), which Claude Code does not.

---

## 31. LSP & Code Intelligence

### Claude Code

An `LSP` tool (definitions, references, type errors) backed by code-intelligence plugins that declare servers in `.lsp.json`.

### Zrb

🔵 `capabilities/lsp/`: **8 tools** — `LspFindDefinition`, `LspFindReferences`, `LspGetDiagnostics`, `LspGetDocumentSymbols`, `LspGetWorkspaceSymbols`, `LspGetHoverInfo`, `LspRenameSymbol` (with dry run, auto-approved only when dry), `LspListServers` — over **24 server configurations** (21 servers + 3 legacy fallbacks), auto-detected on `$PATH`, with `LLM_LSP_PREFERRED_SERVERS`. Post-write diagnostics after every `Write`/`Edit`.

**Status**: ✅ 🔵 **Zrb advantage**

**Difference that matters**: Zrb ships the servers' configs and a richer tool set (workspace symbols, hover, rename); Claude Code needs a plugin per language but lets plugins add servers declaratively. Zrb could accept `.lsp.json` from plugins (§12) for symmetry.

---

## 32. Compaction, Context & Prompt Caching

### Claude Code

`/compact [instructions]`, auto-compaction near the window limit (`/autocompact`, idle compaction), `/context` grid, 1M-token windows by default on current models, `PreCompact`/`PostCompact`, prompt caching with 5-minute default and 1-hour opt-in.

### Zrb

Token-based two-tier summarization (`engine/summarizer/`): per-message pruning at 8 000 tokens, conversational compaction at 75% of the prompt budget (ceiling 200 000), a verbatim tail capped at 12 000 tokens, 🔵 a **verbatim archive** of what compaction replaced (3.25.0), skill bodies re-attached after compaction (3.26.0), timestamps in the summarizer transcript (4.11.0), every compaction's reason and cost logged to `/usage`. Caching: a byte-stable system prompt with volatile state isolated in a `<live-context>` block on the user turn, **plus** explicit requests — `anthropic_cache="5m"`, `openai_prompt_cache_retention="24h"` (`engine/agent/common.py`). `/compress`/`/compact` take no focus argument.

**Status**: ✅ **Fully supported**

**Difference that matters**: Zrb's compaction is more auditable (archive, reasons, cost); Claude Code's is more steerable (focus instructions, summarize-from-here, idle compaction, `/context`). Gap: `/compress <focus>`, `/context`.

**Effort to close**: **Low** (2–3 days).

---

## 33. Prompt Composition & Output Styles

### Claude Code

Output styles (Default, Proactive, Concise, Explanatory, Learning, custom markdown styles with `keep-coding-instructions`), `--system-prompt(-file)`, `--append-system-prompt(-file)`, per-sub-agent system prompts.

### Zrb

🔵 Ordered sections (`LLM_INCLUDE_SECTIONS`: persona, principle, workflow, example, profile, system context, project context) × **per-model profiles** (`minimal`/`standard`/`capable`, with an `auto` ladder; `minimal` also drops delegate tools). Override chain per section: `{LLM_PROMPT_DIR}/{name}.md` → `ZRB_LLM_PROMPT_<NAME>` → base dir → bundled file (`.md` only; `@path` neutralized, 4.9.0). Pluggable live-context providers (time, git delta, worktrees, input source with an STT caveat, mode, goal, todos, background processes, memory). Behavior prompts for emotion, structured speech replies, batch nudging and the finish gate.

**Status**: 🔵 **Zrb advantage** (composition) / 🟡 (no named output styles)

**Difference that matters**: Zrb adapts the prompt to the *model's* capability; Claude Code adapts it to the *user's* preferred style. A Zrb output style is just another section override, so the gap is naming and a switch.

**Effort to close**: **Low** (2–3 days) — `/style` over section overrides, plus `--system-prompt`/`--append-system-prompt` (§2).

---

## 34. Voice, Speech & Embodiment

### Claude Code

`/voice [hold|tap|off]` push-to-talk dictation, 20 languages, streamed to Anthropic; claude.ai login and a local microphone required.

### Zrb

🔵 A full voice stack in `llm/presentation/`, each part opt-in:

- **Dictation**: `/voice` push-to-talk and `/handsfree`; backends `vosk` (default, **offline**), `openai`, `google`, `multimodal`, `sensevoice`, plus Pipecat `whisper`, `moonshine`, `funasr`; approve/deny by voice; wake words; **barge-in** (talk over Zrb) with model-free stop words and a small-model interrupt judge; macOS echo cancellation; follows device changes.
- **Speech output**: `/speech`; `termux`, `say`, `espeak-ng`, `openai`, `gemini`, Pipecat `kokoro`, `piper`, `pocket`; reads replies, approvals and progress aloud, streamed sentence by sentence, with a voice per emotion, `/volume`, malformed-reply repair.
- **Presets**: `LLM_VOICE=off|speak|turns|conversation`.
- **Emotion**: six VRM labels, a reply-opening emoji stripped before display, an `Emotion` hook event that also carries the user's detected tone.
- **Camera / screenshot**: `/photo`, `/screenshot`, agent tools `TakePhoto`/`TakeScreenshot`; a phone page can supply mic, speaker and camera.
- Registries for STT/TTS services exported from `zrb`.

**Status**: ✅ 🔵 **Zrb advantage**

**Difference that matters**: Claude Code has dictation; Zrb has a conversational voice agent — offline-capable, any provider, with speech output, interruption and an embodiment hook.

---

## 35. Multimodal & Attachments

### Claude Code

`Read` handles images, PDFs (with page ranges) and notebooks; `NotebookEdit`; image paste; screenshots from Chrome and computer use.

### Zrb

`/attach`, `--attach`, pasted paths, triggers with attachments, `Read` on images (3.23.0), `/photo`, `/screenshot`, `BrowserScreenshot`. 🔵 **Describe-then-substitute**: when the main model is text-only, images and audio are described by `LLM_MULTIMODAL_MODEL` and the description substituted (`capabilities/tool/multimodal_describe.py`); anything else is dropped with a visible warning. Capability registry per model (image, audio, video, document input; parallel tool calls; forced tool choice) extendable via `model_capabilities.register`. Reloaded sessions show placeholders, not bytes (4.13.0).

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb handles *any* model, including text-only ones; Claude Code assumes a multimodal model. Missing: PDF page ranges and Jupyter notebooks.

**Effort to close**: **Low** (3–4 days).

---

## 36. Provider Coverage & Resilience

### Claude Code

Anthropic API, Claude Platform on AWS, Bedrock, Google Cloud, Microsoft Foundry and LLM gateways; Claude models only (Fable, Opus, Sonnet, Haiku generations, `[1m]` variants); `--fallback-model` / `fallbackModel` (up to 3); effort levels; advisor model.

### Zrb

🔵 Any provider pydantic-ai supports (OpenAI, Anthropic, Google/Vertex, Bedrock, Groq, Mistral, Cohere, xAI, Hugging Face, Ollama, any OpenAI-compatible base URL — which since 4.3.0 works without an API key). A resilience layer no single-vendor tool needs: three-step history sanitization (nil content, orphaned tool calls, role alternation); a retry loop for transient 429/5xx, prompt-too-long (drop a turn), invalid tool calls (one corrective message), missing `reasoning_content` (strip thinking), opaque 400s (collapse to text once) and stale deferred results; typed pydantic-ai errors classified first (3.26.0); empty-completion and parallel-tool-call guards; output salvage when retries run out; per-request pacing; `--thinking` across providers.

**Status**: 🔵 **Zrb advantage**

**Difference that matters**: Claude Code can fall back across Claude models; Zrb can run on anything but has **no fallback chain** — a failing provider fails the run after retries.

**Effort to close**: **Low** (3–5 days) for `LLM_FALLBACK_MODELS` via pydantic-ai's `FallbackModel`.

---

## 37. Todos, Tasks & Background Work

### Claude Code

`TaskCreate/Get/List/Update/Stop` (TodoWrite off by default), Ctrl+T checklist, `/tasks`, `run_in_background` for shell and sub-agents, `Monitor` streaming, Ctrl+B, background sessions (`--bg`, `/background`), long MCP calls auto-backgrounded.

### Zrb

`TodoWrite`/`TodoRead` persisted per session (`~/.zrb/todos/`), re-injected into live context, broadcast to every UI, `/todo` docked panel (4.10.0); goals (§27); plan mode. `Shell(background=True)` + `MonitorProcess` (delta reads since 4.9.0); a command that outruns its timeout keeps running in the background; Ctrl+G moves a running shell aside; **a finished background shell wakes the session** (3.31.0). Background delegations surface through live context but **do not wake** the session.

**Status**: ✅ **Fully supported**

**Difference that matters**: parity on the loop. Missing: background *sessions* (a whole chat detached and re-attachable) and wake-on-completion for background delegations.

**Effort to close**: **Low** (2–3 days) for delegation wake; background sessions follow from §10.

---

## 38. Browser & Computer Use

### Claude Code

Claude in Chrome (acts in the user's real Chrome with their sign-ins), a built-in browser pane in the desktop app, and computer use (desktop screenshots and control) on macOS.

### Zrb

Five Playwright tools (4.7.0, `LLM_BROWSER_ENABLED`, off by default): `BrowserNavigate`, `BrowserSnapshot`, `BrowserClick`, `BrowserType`, `BrowserScreenshot`, with a persistent profile (`~/.zrb/browser-profile`) and a validating CONNECT proxy guarding egress. `TakeScreenshot` can see the desktop; nothing can control it.

**Status**: 🟡 **Partially supported**

**Difference that matters**: Zrb's browser is an agent-owned, sandboxed profile — safer, but not the user's signed-in browser. No desktop control.

**Effort to close**: **Medium** (2–3 weeks) for attaching to a user Chrome via CDP with per-site approval; desktop control is a larger, platform-specific project.

---

## 39. Task Automation Framework

### Claude Code

No general task framework. Scheduling, hooks and workflows cover parts of the space.

### Zrb

🔵 The DAG engine the agent lives inside: `BaseTask`, `Task`, `CmdTask`, `LLMTask`, `LLMChatTask`, `HttpCheck`, `TcpCheck`, `Scheduler`, `BaseTrigger`, `Scaffolder`, `RsyncTask`, `LazyTask` (3.23.0), `make_task`, with dependencies, retries, readiness checks, XCom, cycle detection and generated CLI and web UIs. Every task is callable as an LLM tool (`ListZrbTasks`/`RunZrbTask`) and every LLM run is a task. 🔵 `zrb remote run|check` (3.16–3.18, ADR-0110) runs commands across SSH host inventories with label filters and table/markdown/CSV/JSON reports.

**Status**: 🔵 **Zrb-only**

---

## 40. Editor Features (Vim, Diff)

### Claude Code

Vim editor mode (`/config`), `vimInsertModeRemaps`, external editor (Ctrl+G), and diff viewing via the IDE or the built-in `cc-plugin-diff` mod.

### Zrb

No vim mode, no `/diff`. But answering `e` at an `Edit` approval opens 🔵 an **external diff editor** (`DIFF_EDIT_COMMAND_TPL`: VS Code/Cursor/Zed/Windsurf `--diff`, emacs `ediff`, `nvim -d`, `vimdiff`) and the edited text replaces the tool's arguments — editing a change *before* it applies. Approval diffs mark trailing whitespace and tabs (3.17.0).

**Status**: 🟡 **Partially supported** (upgraded from ❌)

**Effort to close**: **Low** (1 week) — `prompt_toolkit` vi mode (≤1 wk) and `/diff` over `git diff` + `rich` (2–3 d).

---

## 41. Feedback, Telemetry & Onboarding

### Claude Code

`/feedback`, `SendFeedback` drafts, `/bug`/`/share` bundles, OpenTelemetry metrics and events (privacy-gated), `/team-onboarding` + `ShareOnboardingGuide`, `/fewer-permission-prompts` mining transcripts, `/insights`, `/powerup` lessons, `/import codex|gemini|cursor`, `/skill-doctor`, `claude plugin eval`.

### Zrb

No remote telemetry by design. Local usage and request logs (§29); `ZRB_LOGGING_FILE`; a behavioral eval harness (`test/eval/`, 16 fixture repos) outside the package; `zrb memory migrate`.

**Status**: ❌ **Not supported** (by design for the vendor-facing parts)

**Difference that matters**: what transfers to a self-hosted tool is local: an optional OTel exporter over the usage log, transcript-mined permission suggestions, a skill linter, and importing other agents' config.

**Effort to close**: **Low–Medium** (1–2 weeks).

---

## 42. Summary & Roadmap

### Coverage at a glance

| # | Area | Status | Note |
|---|------|--------|------|
| 1 | Surfaces | 🟡 | Terminal + self-hosted web + UI framework vs many vendor surfaces |
| 2 | CLI & Headless | 🟡 | 14 generated inputs; no headless/scripting flags |
| 3 | Interactive TUI | 🟡 | Mid-turn steering + sub-agent picker; no keybinding file or vim |
| 4 | Slash Commands | 🟡 | 21 rebindable families; `/usage`, `/set` close `/cost`, `/config` |
| 5 | Project Instructions | 🟡 | Inlined, budgeted, link-safe; no `@import`, `.local`, rules |
| 6 | Persistent Memory | ✅ | Reviewer-hook memory store, on by default |
| 7 | Hooks | 🟡 | 18 events, agent hooks; CC now has ~35 events + `http` |
| 8 | MCP | 🟡 | Provenance-checked, capped; no OAuth/resources/prompts |
| 9 | Subagents | 🟡 | Strong mechanics + messaging; thin definition frontmatter |
| 10 | Teams & Workflows | ❌ | Largest engine gap |
| 11 | Skills | 🟡 | Parsed-but-ignored `allowed-tools`/`model`/`context`/`agent` |
| 12 | Plugins & Mods | 🟡 | Reads skills/agents from marketplaces; no install or MCP |
| 13 | Permissions | 🟡 | Capability engine + hard asks; no rule syntax in config |
| 14 | Auto Mode | 🟡 | Shell-only, conversation-blind judge |
| 15 | Settings | 🟡 | 407 knobs, `/set`, `config explain`; no layered files |
| 16 | Built-in Tools | 🟡 | 53 tools; no notebooks, PDF ranges, cron tools |
| 17 | Deferred Loading | ✅ | Per-provider design |
| 18 | IDE | ❌ | — |
| 19 | Rewind & Sessions | ✅ | Snapshots catch shell edits; weaker session UX |
| 20 | Web UI & SDK | 🔵 | Self-hosted, loopback-enforced |
| 21 | Artifacts & Docs | ❌ | Hosting gap |
| 22 | Design & Dataviz | 🟡 | Mermaid/KaTeX render; no canvas |
| 23 | Code Review | 🟡 | Skill + CI comment; no typed findings or `--fix` |
| 24 | GitHub & PR Automation | 🟡 | CI templates; no `/ship`-style loop or approvals |
| 25 | Sandboxing | 🟡 | Covers file tools too; no shell network filtering |
| 26 | Remote & Channels | 🟡 | Triggers, MultiUI, face page; no shipped channels or cloud |
| 27 | Scheduling & Goals | 🟡 | Goals at parity; no model-callable timers |
| 28 | Worktrees | 🟡 | Fan-out isolation; no per-agent `isolation:` or `--worktree` |
| 29 | Usage & Cost | ✅ | Per-component, per-hook, compaction and resume cost |
| 30 | Platforms | ✅ | macOS/Linux/Windows + Termux |
| 31 | LSP | ✅ 🔵 | 8 tools over 24 configs |
| 32 | Compaction & Caching | ✅ | Archived, costed; no focus argument |
| 33 | Prompt Composition | 🔵 | Per-model profiles; no named output styles |
| 34 | Voice & Embodiment | ✅ 🔵 | Offline STT, TTS, barge-in, emotion |
| 35 | Multimodal | 🟡 | Describe-then-substitute; no PDF ranges/notebooks |
| 36 | Providers | 🔵 | Any provider + deep recovery; no fallback chain |
| 37 | Todos & Background | ✅ | Background shell wakes the session |
| 38 | Browser & Computer Use | 🟡 | Agent-owned Playwright browser |
| 39 | Task Framework | 🔵 | DAG engine + SSH fleet execution |
| 40 | Vim & Diff | 🟡 | External diff-edit on approval; no vim |
| 41 | Feedback & Telemetry | ❌ | Local logs only, by design |

**Tally** (41 rows; two rows carry ✅ 🔵): ✅ 9 · 🟡 24 · ❌ 4 · 🔵 6. At 3.0.0 the ❌ count was 7.

### Where Zrb is a genuine superset

1. **Any provider**, with a resilience layer a single-vendor tool never needs.
2. **A task automation framework** the agent lives inside — DAG, retries, scheduling, SSH fleet execution — with tasks callable as tools and agents callable as tasks.
3. **Model-adaptive prompt composition**: sections × per-model profiles, with section-level overrides.
4. **A conversational voice stack**: offline dictation, speech output, barge-in, echo cancellation, emotion, phone face page.
5. **A self-hosted web UI and chat API**, loopback-enforced, with browser-side approvals.
6. **UI as a library**: `SimpleUI`/`EventDrivenUI`/`BaseUI`, `MultiUI`, triggers and multiplexed approvals.
7. **Mid-turn steering** and a user-addressable sub-agent picker.
8. **Stronger fixed safety floors**: hard asks, MCP config provenance, a conversation-blind shell judge, a sandbox that covers Zrb's own file tools.
9. **Auditable context management**: verbatim compaction archive, compaction reasons and cost, skill re-attachment.
10. **Granular local usage accounting** per component, per hook, per tool, with resume cost.
11. **A disciplined memory store** written by a reviewer hook, with bounded core, tiers and retirement reasons.
12. **A richer bundled LSP client** (8 tools, 24 configs, post-write diagnostics).
13. **Snapshots that capture shell edits**, on by default.
14. **Describe-then-substitute multimodal** for text-only models.
15. **Discoverable, white-labelable config**: 407 knobs, `config explain`, `/set`, configurable prefix.
16. **Drop-in Claude Code compatibility** for `.claude/` skills, agents, command hooks, marketplace and installed plugins, and claude.ai-synced skills.
17. **No subscription, no telemetry**, runs on Termux and air-gapped.

### Recommended priority

#### Phase 1 — correctness and exposure (4–6 weeks)

1. **Enforce skill frontmatter** Zrb already parses — `allowed-tools`, `model`, `context: fork`, `agent` — so imported Claude skills behave as written (1 wk). *This is a correctness bug, not a feature.*
2. **Headless CLI**: `--max-turns`, `--system-prompt`/`--append-system-prompt`, `--continue`/`--resume`, `--output-format json|stream-json`, `--permission-mode` (+ `dontAsk`), `--allowed-tools`/`--disallowed-tools`, `--add-dir`, `--max-budget-usd` (1 wk).
3. **Permission rule syntax** `Tool(pattern)` in `LLM_PERMISSIONS`, mapped onto the existing `Rule` (2–3 d).
4. **Management commands**: `/clear`, `/context`, `/permissions`, `/status`, `/mcp`, `/hooks`, `/agents`, `/export`, `/diff` (1 wk).
5. **Session UX**: picker on bare `/load`, `/fork`, Esc-Esc rewind, `/compress <focus>` (3–5 d).
6. **Model-callable timers**: `Cron*` tools and `/loop` over `Scheduler`, delivered like background wake; delegation completion also wakes (1 wk).
7. **Tools**: notebooks (`Read` + `NotebookEdit`), PDF page ranges, a typed `ReportFindings` (1 wk).
8. **Instructions**: `CLAUDE.local.md`, `.claude/rules/` with `paths`, a bounded in-repo `@import`; `.claude/commands/*.md` loader (1 wk).
9. **Provider fallback chain** (`LLM_FALLBACK_MODELS`) and a user price map + budget cap (1 wk).

#### Phase 2 — capability (8–12 weeks)

10. Shell network sandboxing reusing the browser's CONNECT proxy (2 wk).
11. Extend the judge into an auto mode: all acting tools, prose allow/deny rules, default-on option (3–4 wk).
12. MCP: headers + OAuth, resources, prompts-as-commands, `zrb mcp` CLI (2–3 wk).
13. Agent definitions: `isolation`, `permissionMode`, `maxTurns`, `skills`, `mcpServers`, `hooks`, `background`; a fork type; `--worktree` (2 wk).
14. Hooks: `http` handler, `if`/`once`/`statusMessage`, worktree/model-switch/cwd/config events (1–2 wk).
15. Plugins: `.mcp.json`, `commands/`, namespacing, `zrb plugin add|list|remove` (2 wk).
16. A packaged `ship` loop — commit, PR, watch checks and comments via background wake — plus a review Action (2–3 wk).
17. Keybindings file + vim mode + status-line template (2 wk).
18. Layered settings files (1 wk).
19. Ship Telegram/Discord as opt-in channels with sender allowlists (1–2 wk).

#### Phase 3 — structural (3–6 months)

20. A model-authored **workflow runtime** over the DAG and fan-out, with resumable cached agent results (6–10 wk).
21. **Local artifacts**: versioned pages from `zrb server`, a page store, comments relayed as triggers (6–8 wk).
22. Cross-session agent addressing and background sessions (2–3 mo).
23. An IDE bridge (ACP) over the chat API (4–6 wk), then native extensions.
24. Cloud sessions and cloud scheduling (infrastructure, not code).

### Net assessment

**Since 3.0.0, Zrb closed most of the gaps that were about the agent loop itself.** It now has a safety judge, cost accounting, rewind by default, wake-on-background-completion, inter-agent messaging, goals with a finish gate, an always-on memory store, a browser, live settings and real Claude-plugin discovery. Three of the seven former ❌ rows (auto mode, GitHub/CI, diff editing) moved up, and the 🟡 usage row became ✅. On the local agent loop Zrb is at parity, and in several places — voice, steering, compaction auditability, safety floors, usage granularity, LSP — it is ahead.

**Claude Code did not stand still. It moved its lead from features to *platform*.** The distinctive Claude Code work of the last few months is mostly outside the loop:
- **Ship**: PR watching, approvals, cloud review.
- **Artifacts**: design, slides, docs and sheets as shareable stateful pages.
- **Orchestration**: workflows as a saved, plugin-distributed asset; agent view; cross-session messaging.
- **Policy**: auto mode on by default, with prose rules and admin locks.
- **Extension**: mods, channels, ~35 hook events.

Each of these leans on Claude Code being an operated service with identity, hosting and a marketplace.

**Zrb's remaining gaps fall into three groups.**
- **Surface (Phase 1).** Flags, commands, rule syntax and session UX. The machinery for each already exists.
- **One correctness issue.** Skill frontmatter is parsed but not enforced. It deserves to be first because it makes imported Claude skills misbehave silently.
- **Platform (Phase 3).** Workflows, artifacts, cross-session agents and IDE. These are where Zrb would have to become a host to compete. A self-hosted version of each is possible on top of the DAG, the web server and the trigger system Zrb already has.

The summary from the last edition still holds, but sharper: Claude Code is a product growing a platform, and Zrb is an engine that has caught up on the loop. What remains for Zrb is exposure, plus a decision on how much platform a self-hosted tool should own.

---

*Zrb 4.13.0 · Claude Code 2.1.346 · 2026-12-12*
