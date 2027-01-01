🔖 [Documentation Home](../README.md) > [Agent](README.md) > Claude Code Compatibility

# Claude Code Compatibility

Your existing Claude Code setup (instruction files, skills, sub-agents, hooks, plugins) works inside zrb. This page is the compatibility matrix: what is read, where differences change outcomes, and which page documents each piece. Weighing zrb against Claude Code and other harnesses instead? See [Choosing Between Agent Harnesses](harness-comparison.md).

## Table of Contents

- [Compatibility matrix](#compatibility-matrix)
- [Use your Claude config directory](#use-your-claude-config-directory)
- [Differences from Claude Code](#differences-from-claude-code)
- [Related](#related)

## Compatibility matrix

| Claude Code feature | File pattern | Supported | Differences worth knowing | Documented on |
| --- | --- | --- | --- | --- |
| Project instructions | `CLAUDE.md` (also `AGENTS.md`, `GEMINI.md`; `README.md` is listed, never inlined) | Yes | Files are found in `~/.claude/` and in every directory from the filesystem root down to the working directory, and are inlined into the system prompt within a byte budget (`ZRB_LLM_PROJECT_INSTRUCTIONS_MAX_BYTES`), nearest file first | [Prompts](prompts.md) |
| Skills | `SKILL.md`, `*.skill.md`; zrb adds `SKILL.py`, `*.skill.py` | Yes | Also reads skills synced from claude.ai (`~/.claude/skills/synced/`) and plugin skills; the frontmatter is a superset of what zrb acts on | [Skills](skills.md) |
| Sub-agents | `AGENT.md`, `*.agent.md`, any plain `*.md` in an `agents/` directory; zrb adds `AGENT.py`, `*.agent.py` | Yes | `tools` accepts a list or a comma-separated string; a name matching no tool is silently dropped; `Bash` is an alias for `Shell` | [Sub-agents](sub-agents.md) |
| Hooks | `hooks.json`, `hooks/`, the `hooks` block of `settings.json` and `settings.local.json` | Mostly | Sequential rather than parallel execution, first-decisive-wins conflict resolution, a subset of events and matcher values; see [Differences from Claude Code](#differences-from-claude-code) | [Hooks](hooks.md) |
| Plugins | A directory with `.claude-plugin/plugin.json`, plus `skills/` and `agents/` | Yes | Marketplace checkouts and installed-plugin caches are read through `installed_plugins.json`. Hooks are read from `hooks.json` and `hooks/` directly under each `ZRB_LLM_PLUGIN_DIRS` path, not from inside each plugin | [Plugins](plugins.md) |
| Config directory | `~/.claude/`, or `$CLAUDE_CONFIG_DIR` | Yes | Point `ZRB_LLM_CONFIG_DIR_NAMES` at it; see below | [Skills](skills.md) |

Use `AGENTS.md` for technical project documentation and `CLAUDE.md` for Claude-specific instructions; zrb reads both.

## Use your Claude config directory

Claude Code reads its config directory from `$CLAUDE_CONFIG_DIR` when it is set, and from `~/.claude` otherwise. One `ZRB_LLM_CONFIG_DIR_NAMES` entry points zrb at the same directory for skills, sub-agents, hooks, plugins and the user-level `CLAUDE.md`:

```bash
export ZRB_LLM_CONFIG_DIR_NAMES=".claude:.zrb:$CLAUDE_CONFIG_DIR"
```

The variable *replaces* the default list, so name `.claude` and `.zrb` again if you still want them. How an absolute entry is scanned is explained on [Skills](skills.md).

## Differences from Claude Code

The hook runtime is a separate implementation. The differences below **change outcomes**, so adjust a ported hook that relies on any of them.

### Behavioral differences

| # | Area | Claude Code | Zrb |
| --- | --- | --- | --- |
| 1 | **Multi-hook execution** | All matching hooks run **in parallel**; identical commands are deduplicated | Hooks run **sequentially**, ordered by the zrb-only `priority` field |
| 2 | **Conflict resolution** | **Most-restrictive wins** (`deny` > `defer` > `ask` > `allow`) regardless of order | **First decisive result wins** (highest priority first) |
| 3 | **`additionalContext` from multiple hooks** | Merged from **all** hooks | Only the **first** non-empty value is used; the rest are dropped |
| 4 | **`PostToolUse` block** | Tool already ran; block halts the turn and feeds the reason back — **the tool result stays** in context | Block **discards** the tool result and replaces it with a "Tool result blocked…" message |
| 5 | **`PreToolUse` `permissionDecision: "ask"`** | Always shows the approval prompt | Forces the prompt **only on the approval path** (tools that require approval). For auto-approved tools it degrades to "proceed" — there is no prompt to show |
| 6 | **`SubagentStop` blocking** | Supports `decision: "block"` to force the subagent to continue | **Observe-only** — a block is ignored |
| 7 | **`Notification` firing** | Fires for permission prompts, 60s idle, auth, elicitation, etc. | Fires only for elicitation (`notification_type='elicitation_dialog'`, from the ask/question tool). No permission-prompt or idle notifications — permission prompts route to the `PermissionRequest` event instead, and there is no idle timer |
| 8 | **Legacy `decision: "approve"`** | Auto-approves a `PreToolUse` call (deprecated form) | Ignored — auto-approve only via `permissionDecision: "allow"` |

### Matcher value coverage

Matchers fire on a subset of Claude's values:

| Event | Claude values | Zrb values |
| --- | --- | --- |
| `SessionStart` (`source`) | `startup`, `resume`, `clear`, `compact` | `startup`, `resume` only |
| `PreCompact` / `PostCompact` (`trigger`) | `manual`, `auto` | `auto` only |
| `StopFailure` (`error_type`) | includes `max_output_tokens`, `oauth_org_not_allowed`, `billing_error` | uses `context_length` (not `max_output_tokens`); lacks `oauth_org_not_allowed` / `billing_error` |

A matcher keyed on a value zrb never emits simply never fires.

### Events and types zrb does not implement

- **Claude-only events** (no zrb counterpart): `Setup`, `UserPromptExpansion`, `PostToolBatch`, `PermissionDenied`, `TeammateIdle`, `Elicitation` / `ElicitationResult`, `FileChanged`, `CwdChanged`, `ConfigChange`, `InstructionsLoaded`, `TaskCreated` / `TaskCompleted`, `WorktreeCreate` / `WorktreeRemove`, `MessageDisplay`.
- **Claude-only hook types / options**: `http` and `mcp_tool` hook types, the `if` argument-level filter (e.g. `Bash(git *)`), `asyncRewake` / `once`, command exec-form `args`, and `disableAllHooks`. (`async` is honored.) From a Claude-format `settings.json`, zrb loads `command` hooks only — any other type is skipped; `prompt` and `agent` hooks exist only in zrb's own hook files. A Claude-format hook without a `timeout` gets `ZRB_HOOKS_TIMEOUT` (30s), not Claude Code's 600s.

### Zrb-only events

- `PreCommand` / `PostCommand` — bracket a UI command in the chat TUI (Claude's nearest analogue is `UserPromptExpansion`, with a different contract).
- `PermissionResolved` — the interactive approval's answer is known; observe-only. Claude's nearest analogue is `PermissionDenied`, which fires only on a denial.
- `Emotion` — observe-only; fires with `emotion` and `emotion_source` (`user` or `assistant`) when `ZRB_LLM_EMOTION_ENABLED` is on (see [Hooks → Emotion](hooks.md#emotion)).

### What ports cleanly

Single-hook configurations using the common contract behave the same in both: `PreToolUse` deny / allow / `updatedInput` / `permissionDecisionReason`, `UserPromptSubmit` block + `continue: false` + `additionalContext`, `SessionStart` `additionalContext` (including plain-stdout-as-context), `Stop` block-to-continue (8-block cap, `stop_hook_active`) and `systemMessage` extension (its own separate 8-message cap), `PermissionRequest` `decision.behavior`, `PreCompact` block, and tool-name matchers (including the `Bash` / `Task` aliases).

## Related

- [Hooks](hooks.md): the hook system these differences apply to
- [Skills](skills.md): `SKILL.md` format, discovery paths and the synced-skills bucket
- [Sub-agents](sub-agents.md): `AGENT.md` format and discovery paths
- [Prompts](prompts.md): how project instruction files enter the system prompt
- [Plugins](plugins.md): plugin directories and the Python plugin API
- [Choosing Between Agent Harnesses](harness-comparison.md): zrb next to Claude Code and other harnesses

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Claude Code Compatibility
