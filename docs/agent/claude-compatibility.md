🔖 [Documentation Home](../README.md) > [Agent](README.md) > Claude Code Compatibility

# Claude Code Compatibility

Zrb is compatible with **Claude Code** configurations: your existing Claude skills, agents and hooks work inside Zrb's automated workflows.

> 💡 Weighing zrb against Claude Code and other harnesses (opencode, DeepSeek Harness, Pi)? See [Choosing Between Agent Harnesses](harness-comparison.md).

---

## Table of Contents

- [Project Instructions](#1-project-instructions-claudemd)
- [Skills](#2-skills-skillmd)
- [Agents and Subagents](#3-agents-and-subagents-agentmd)
- [Hooks](#4-hooks-hooksjson)
- [Plugins](#5-plugins)
- [Quick Reference](#quick-reference)

---

## 1. Project Instructions (CLAUDE.md)

Zrb automatically detects `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, and `README.md` in `~/.claude/` and in every directory from the filesystem root down to your current working directory.

Project instruction files are inlined into the system prompt by default, so the model starts with the rules instead of being told to go read them:

- `AGENTS.md`, `CLAUDE.md` and `GEMINI.md` are inlined nearest file first, within `ZRB_LLM_PROJECT_INSTRUCTIONS_MAX_BYTES` (24,000 by default). The nearest file is truncated to fit rather than dropped; after it, the walk stops at the first file that does not fit, and everything broader stays listed by path.
- A file that only points at another one — `CLAUDE.md` holding `@AGENTS.md` — is skipped and listed as a pointer to what the prompt already carries. When the budget dropped the file it points at, the pointer is inlined instead: it is then the only route to those rules.
- An `@path` inside an inlined file is shown as a path, never fetched, so nothing outside the budget reaches the prompt.
- A symlinked or hardlinked instruction file is listed but never inlined: the link can name any readable file on the machine, and a hardlink is that file's own bytes under another name.
- `README.md` is never inlined. It is documentation to search, not rules to obey.
- Files in your home directory or `~/.claude/` are listed separately as user-level guidance, to read only when relevant.

Set `ZRB_LLM_INJECT_PROJECT_INSTRUCTIONS_ENABLED=off` to keep the list-only behavior.

> 💡 **Tip:** Use `AGENTS.md` for technical project documentation and `CLAUDE.md` for Claude-specific instructions.

---

## 2. Skills (SKILL.md)

Zrb supports Claude-style skills. A skill is defined by a `SKILL.md` (or `*.skill.md`) file; zrb also accepts Python skills as `SKILL.py` / `*.skill.py`.

### Discovery Paths

| Location | Type |
|----------|------|
| `~/.claude/skills/` | User-level (Claude) |
| `~/.claude/skills/synced/<bucket>/<name>/SKILL.md` | Skills downloaded from claude.ai |
| `~/.zrb/skills/` | User-level (Zrb) |
| `.claude/skills/`, `.zrb/skills/` in every directory from the filesystem root down to the current directory | Project-level |
| `<config dir>/plugins/<plugin>/skills/` | Plugins inside any of the config dirs above |
| `~/.claude/plugins/cache/<marketplace>/<plugin>/<version>/skills/` | Installed plugins, located through `installed_plugins.json` |
| `~/.claude/plugins/marketplaces/<marketplace>/skills/` | Marketplace checkouts |
| `ZRB_LLM_PLUGIN_DIRS` | Plugin directories (see [Plugins](#5-plugins)) |

Claude Code downloads the skills enabled on a claude.ai account into `~/.claude/skills/synced/`, one bucket directory per account or workspace: `synced/<bucket>/<name>/SKILL.md`. Zrb scans each bucket as its own root, so it reads them without widening the scan of any other directory — the walk is bounded by the number of buckets, not by the size of the tree. A skill you wrote yourself wins the name: synced skills are scanned first, and a later directory overrides an earlier one. These are **remote** files — Anthropic ships and rewrites them — so a skill from `synced/` carries the same trust as anything else on disk; zrb does not sandbox the commands a skill asks for.

Claude Code reads its config directory from `$CLAUDE_CONFIG_DIR` when it is set, and from `~/.claude` otherwise — never both. Zrb's config-dir names accept an absolute path, so one entry points it at the same directory for skills, sub-agents, hooks, plugins and the user-level `CLAUDE.md`:

```bash
export ZRB_LLM_CONFIG_DIR_NAMES=".claude:.zrb:$CLAUDE_CONFIG_DIR"
```

Two things about that line. An absolute entry is a root in its own right: it is scanned once, as a user tier, and never appended to the project walk — appended there, it would come after the project's own directories and let a user skill override a project skill of the same name. And the variable *replaces* the default list rather than extending it, so `.claude` and `.zrb` have to be named if you still want them; setting it to just `$CLAUDE_CONFIG_DIR` drops both. On Windows the separator is `;`, not `:`.


### Skill Format

Skills can use YAML frontmatter for metadata:

```markdown
---
name: my-custom-skill
description: Performs a specialized task
user-invocable: true
---
# My Custom Skill

Detailed instructions for the LLM on how to perform this skill.
```

| Field | Description |
|-------|-------------|
| `name` | Skill identifier (the `/name` command) |
| `description` | Brief description |
| `user-invocable` | Default `true`; `false` hides it from the `/` menu |
| `disable-model-invocation` | `true` stops the model from activating it on its own (user-invocable only) |
| `argument-hint` | Shown in autocomplete, e.g. `[filename]` |
| `allowed-tools` | Tools usable without a permission prompt while the skill is active (list or comma-separated string) |
| `model` | Model override applied while the skill runs |
| `context` | `fork` runs the skill in a sub-agent instead of the current context |
| `agent` | Sub-agent type to use when `context` is `fork` |
| `preload` | Skill names whose bodies render with this one, ahead of it (list or comma-separated string) |

### Companion Files

When a skill lives in its own dedicated directory with a `SKILL.md` or `SKILL.py` entry point, other files in that directory (scripts, templates, configs, reference docs) are **auto-discovered** and surfaced to the LLM on activation. This allows skill authors to bundle helper tooling alongside instructions.

**Convention:** `SKILL.md` / `SKILL.py` in a subdirectory enables companion discovery. Flat `*.skill.md` files shared across a directory do not — they share the namespace with other skills and companions aren't unambiguous.

Example directory structure:

```mermaid
flowchart LR
    Root[".zrb/skills/"] --> Skill["my-deploy-skill/"]
    Skill --> Def["SKILL.md"]
    Skill --> Scripts["scripts/"]
    Skill --> Conf["deploy-config.yaml"]
    Scripts --> Deploy["deploy.sh"]
    Scripts --> Rollback["rollback.sh"]
```

When the skill is activated (via `/my-deploy-skill` or `ActivateSkill`), the LLM sees the companion file listing and can read or use them during execution.

The `ActivateSkill` tool also returns the skill directory path and companion file listing alongside the skill content.

The walk is bounded so a skill directory that is really a checkout stays cheap: it descends five levels, skips hidden directories and the directories a skill scan skips (`node_modules`, `venv`, `__pycache__`, ...), does not follow symlinked directories, and lists at most 200 files.

---

## 3. Agents and Subagents (AGENT.md)

Zrb can spawn subagents defined in Claude-style `AGENT.md` (or `*.agent.md`) files — or, as in Claude Code, any plain `*.md` file inside an `agents/` directory. Python agents (`AGENT.py` / `*.agent.py`) are accepted too. Zrb's built-in agents are split into two groups: `core_agents/` is always available, while the optional `agents/` directory is controlled by `ZRB_LLM_BUILTIN_AGENTS_ENABLED`. Core agents are listed before optional agents when Zrb advertises available delegates.

### Discovery Paths

| Location | Type |
|----------|------|
| `~/.claude/agents/` | User-level (Claude) |
| `~/.zrb/agents/` | User-level (Zrb) |
| `.claude/agents/`, `.zrb/agents/` in every directory from the filesystem root down to the current directory | Project-level |
| `<config dir>/plugins/<plugin>/agents/` | Plugins inside any of the config dirs above |
| `ZRB_LLM_PLUGIN_DIRS` | Plugin directories (see [Plugins](#5-plugins)) |
| `src/zrb/llm_plugin/core_agents/` | Zrb built-in core agents (always available) |
| `src/zrb/llm_plugin/agents/` | Zrb optional built-in agents (toggleable) |

### Agent Format

Agents use YAML frontmatter to define their identity and capabilities:

```markdown
---
name: specialized-coder
description: Expert in a specific domain
model: openai:gpt-4o
tools: [Read, Grep]
---
# Specialized Coder Prompt

You are an expert coder specializing in...
```

Tool names are zrb's tool names (`Read`, `Write`, `Edit`, `Grep`, `Glob`, `Shell`, …); Claude's `Bash` is accepted as an alias for `Shell`, and a name that matches no tool is silently dropped. Both YAML list (`[Read, Glob]`) and comma-separated string (`Read, Glob, Grep`) formats are accepted for `tools` and `disallowedTools`, matching the [Claude Code sub-agent spec](https://code.claude.com/docs/en/sub-agents#supported-frontmatter-fields).

| Field | Description |
|-------|-------------|
| `name` | Agent identifier |
| `description` | Brief description for delegation |
| `model` | LLM model for this agent |
| `tools` | Allowlist of available tools. Accepts a YAML list (`[Read, Glob]`) or a comma-separated string (`Read, Glob, Grep`) |
| `disallowedTools` | Denylist of tools to remove. Accepts the same formats as `tools`. Applied after `tools` |
| `inherit_sections` | Prompt sections copied from the delegating task (list or comma-separated string); omitted inherits the default set, `[]` inherits none |

---

## 4. Hooks (hooks.json)

Zrb supports Claude-compatible lifecycle hooks, read from `hooks.json` and `hooks/` under `~/.zrb/`, `~/.claude/`, and the `.zrb/`/`.claude/` directories from the filesystem root down to the current directory, plus the `hooks` block of Claude's `settings.json`/`settings.local.json`. See the [Hooks Guide](hooks.md) for the full [discovery order](hooks.md#hook-locations) and configuration.

### Differences from Claude Code

The runtime is a separate implementation; the differences below **change outcomes**, so adjust a ported hook that relies on any of them.

#### Behavioral differences

| # | Area | Claude Code | Zrb |
|---|------|-------------|-----|
| 1 | **Multi-hook execution** | All matching hooks run **in parallel**; identical commands are deduplicated | Hooks run **sequentially**, ordered by the zrb-only `priority` field |
| 2 | **Conflict resolution** | **Most-restrictive wins** (`deny` > `defer` > `ask` > `allow`) regardless of order | **First decisive result wins** (highest priority first) |
| 3 | **`additionalContext` from multiple hooks** | Merged from **all** hooks | Only the **first** non-empty value is used; the rest are dropped |
| 4 | **`PostToolUse` block** | Tool already ran; block halts the turn and feeds the reason back — **the tool result stays** in context | Block **discards** the tool result and replaces it with a "Tool result blocked…" message |
| 5 | **`PreToolUse` `permissionDecision: "ask"`** | Always shows the approval prompt | Forces the prompt **only on the approval path** (tools that require approval). For auto-approved tools it degrades to "proceed" — there is no prompt to show |
| 6 | **`SubagentStop` blocking** | Supports `decision: "block"` to force the subagent to continue | **Observe-only** — a block is ignored |
| 7 | **`Notification` firing** | Fires for permission prompts, 60s idle, auth, elicitation, etc. | Fires only for elicitation (`notification_type='elicitation_dialog'`, from the ask/question tool). No permission-prompt or idle notifications — permission prompts route to the `PermissionRequest` event instead, and there is no idle timer |
| 8 | **Legacy `decision: "approve"`** | Auto-approves a `PreToolUse` call (deprecated form) | Ignored — auto-approve only via `permissionDecision: "allow"` |

> The `exit 2` reason channel (stderr), `PostToolUse` `additionalContext`, and the `Notification` matcher field (`notification_type`) **were** divergences and are now Claude-compatible — see the [changelog](../changelog/README.md).

#### Matcher value coverage (matchers fire on a subset of Claude's values)

| Event | Claude values | Zrb values |
|-------|---------------|------------|
| `SessionStart` (`source`) | `startup`, `resume`, `clear`, `compact` | `startup`, `resume` only |
| `PreCompact` / `PostCompact` (`trigger`) | `manual`, `auto` | `auto` only |
| `StopFailure` (`error_type`) | includes `max_output_tokens`, `oauth_org_not_allowed`, `billing_error` | uses `context_length` (not `max_output_tokens`); lacks `oauth_org_not_allowed` / `billing_error` |

A matcher keyed on a value zrb never emits simply never fires.

#### Events and types zrb does not implement

- **Claude-only events** (no zrb counterpart): `Setup`, `UserPromptExpansion`, `PostToolBatch`, `PermissionDenied`, `TeammateIdle`, `Elicitation` / `ElicitationResult`, `FileChanged`, `CwdChanged`, `ConfigChange`, `InstructionsLoaded`, `TaskCreated` / `TaskCompleted`, `WorktreeCreate` / `WorktreeRemove`, `MessageDisplay`.
- **Claude-only hook types / options**: `http` and `mcp_tool` hook types, the `if` argument-level filter (e.g. `Bash(git *)`), `asyncRewake` / `once`, command exec-form `args`, and `disableAllHooks`. (`async` is honored.) From a Claude-format `settings.json`, zrb loads `command` hooks only — any other type is skipped; `prompt` and `agent` hooks exist only in zrb's own hook files. A Claude-format hook without a `timeout` gets `ZRB_HOOKS_TIMEOUT` (30s), not Claude Code's 600s.

#### Zrb-only events (no Claude counterpart)

- `PreCommand` / `PostCommand` — bracket a UI command in the chat TUI (Claude's nearest analogue is `UserPromptExpansion`, with a different contract).
- `PermissionResolved` — the interactive approval's answer is known; observe-only. Claude's nearest analogue is `PermissionDenied`, which fires only on a denial.
- `Emotion` — observe-only; fires with `emotion` and `emotion_source` (`user` or `assistant`) when `ZRB_LLM_EMOTION_ENABLED` is on (see [Hooks → Emotion](hooks.md#emotion)).

#### What ports cleanly

Single-hook configurations using the common contract behave the same in both: `PreToolUse` deny / allow / `updatedInput` / `permissionDecisionReason`, `UserPromptSubmit` block + `continue: false` + `additionalContext`, `SessionStart` `additionalContext` (including plain-stdout-as-context), `Stop` block-to-continue (8-block cap, `stop_hook_active`) and `systemMessage` extension (its own separate 8-message cap), `PermissionRequest` `decision.behavior`, `PreCompact` block, and tool-name matchers (including the `Bash` / `Task` aliases).

---

## 5. Plugins

Zrb's plugin system is built on top of these compatibility layers. By setting `ZRB_LLM_PLUGIN_DIRS` to a colon-separated (semicolon on Windows) list of paths, you can distribute and share collections of agents and skills that follow the Claude standard.

```bash
export ZRB_LLM_PLUGIN_DIRS="/opt/zrb-plugins:/home/user/my-plugins"
```

Each listed path is a directory **of** plugins. A plugin is a subdirectory carrying a `.claude-plugin/plugin.json` manifest; its `skills/` and `agents/` are loaded:

```
/opt/zrb-plugins/
└── my-plugin/
    ├── .claude-plugin/plugin.json
    ├── skills/
    └── agents/
```

Claude's own plugins root follows the same shape in more than one place, and zrb reads all of them: a plugin checked out directly, a plugin a marketplace checkout publishes under `plugins/<plugin>/` (the marketplace manifest's `source` is what decides; a marketplace may also publish skills from its own root), and an installed plugin unpacked under `cache/` — the last located through the `installPath` that `installed_plugins.json` records, because the cache path carries a version directory no fixed pattern can guess. When a marketplace checkout and an installed copy publish the same skill, the installed copy wins.

Hooks are the exception: they are read from `hooks.json` and `hooks/` directly under each listed path, not from inside each plugin (see [Hook Locations](hooks.md#hook-locations)).

---

## Quick Reference

| Feature | File Pattern | Discovery Path |
|---------|--------------|----------------|
| Project Instructions | `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `README.md` | `~/.claude/`, then root → current dir (instruction files inlined within a byte budget; `README.md` listed only) |
| Skills | `SKILL.md`, `*.skill.md`, `SKILL.py`, `*.skill.py` | `skills/` directories, `skills/synced/<bucket>/`, and each plugin's `skills/` |
| Agents | `AGENT.md`, `*.agent.md`, `*.md` in `agents/`, `AGENT.py`, `*.agent.py` | `agents/` directories (plus zrb's built-in `core_agents/`) |
| Hooks | `hooks.json`, `*.json`/`*.yaml`/`*.hook.py`, `settings.json` `hooks` block | `.claude/`, `.zrb/`, `hooks/` directories |

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Claude Code Compatibility
