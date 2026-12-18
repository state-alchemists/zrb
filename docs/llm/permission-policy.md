🔖 [Documentation Home](../README.md) > [LLM](./) > Permission Policy

# Permission Policy System

Zrb includes a first-match-wins permission system that decides which tools an LLM agent may call. It is a security gate: an agent stays inside the boundaries you set even when YOLO mode is on.

> **Permission vs. sandbox.** The permission policy controls *intent* — which tool calls the user agrees to. The opt-in [sandbox](sandbox.md) controls *blast radius* — what an approved call can actually touch on the filesystem. At execution time the two gates (defined in `agent/gates.py`) run back-to-back in the tool wrappers in `agent/common.py`: `permission_gate` first, then `sandbox_gate`.

---

## Table of Contents

- [Overview](#overview)
- [How it Works](#how-it-works)
- [Defining a Policy](#defining-a-policy)
- [The Precedence Chain](#the-precedence-chain)
- [Strict ASK (YOLO Override)](#strict-ask-yolo-override)
- [Configuration](#configuration)

---

## Overview

The Permission Policy system allows you to define rules based on **Capabilities** (e.g., `READ`, `EDIT`, `EXECUTE`) and **Tool Names**. Each rule specifies an action: `ALLOW`, `DENY`, or `ASK`.

- **`ALLOW`**: The tool call is automatically approved (auto-YOLO for this specific case).
- **`DENY`**: The tool call is blocked silently; the model receives a "Blocked" message, and no user prompt is shown.
- **`ASK`**: The user must explicitly approve the tool call via the UI or approval channel.

---

## How it Works

The system evaluates tool calls through an **Execution Gate** before they are actually invoked.

```mermaid
graph TD
    A[LLM Tool Call] --> B{Execution Gate}
    B -->|MATCH: DENY| C[Block + Return Error to LLM]
    B -->|MATCH: ALLOW| D[Execute Immediately]
    B -->|MATCH: ASK| E[Prompt User for Approval]
    B -->|NO MATCH| F{YOLO Enabled?}
    F -->|Yes| D
    F -->|No| E
```

### Capabilities

The `Capability` enum lives in `src/zrb/llm/capabilities/permission/capability.py`; the built-in tools are tagged where they are defined under `src/zrb/llm/capabilities/tool/` and seeded in `src/zrb/llm/engine/agent/tool_seed.py`:

| Capability | Description | Example Tools |
|------------|-------------|---------------|
| `READ` | Pure-read operations | `Read`, `LS`, `Glob`, `Grep` |
| `EDIT` | Filesystem mutation | `Write`, `Edit` |
| `EXECUTE` | Arbitrary side effects | `Shell`, `RunZrbTask` |
| `NETWORK` | Outbound network access | `WebSearch`, `WebFetch` |
| `DELEGATE` | Spawning sub-agents | `DelegateToAgent` |
| `META` | Harness control | `TodoWrite`, `AskUserQuestion` |
| `UNKNOWN` | Untagged (e.g. third-party or MCP tools) | — |

#### Tagging your own tools

A tool you add is `UNKNOWN` until you tag it, so a rule like `read:allow` never matches it and [Plan Mode](plan-mode.md) denies it. Tag the callable before registering it:

```python
from zrb.llm.capabilities.permission import Capability, tag


def lookup_ticket(ticket_id: str) -> str:
    """Return a ticket's title and status."""
    ...


llm_chat.append_tool(tag(lookup_ticket, Capability.READ))
```

For a tool defined inside a toolset, where the original callable is not what zrb sees, put the tag in its definition's metadata instead: `metadata=capability_metadata(Capability.READ)`, also from `zrb.llm.capabilities.permission`.

---

## Defining a Policy

A `PermissionPolicy` is an ordered tuple of `Rule` objects.

```python
from zrb.llm.capabilities.permission import PermissionPolicy, Rule, ALLOW, DENY, ASK, Capability

my_policy = PermissionPolicy(
    (
        # Deny editing any .env or .git files
        Rule("Edit", DENY, arg_pattern="*.env"),
        Rule("Edit", DENY, arg_pattern="**/.git/**"),
        # Allow all reads
        Rule(Capability.READ, ALLOW),
        # Force confirmation for all shell commands
        Rule("Shell", ASK),
        # Deny everything else by default
        Rule("*", DENY),
    )
)
```

### Rule Matching

Rules can match on:
1.  **Exact Tool Name:** e.g., `"Shell"`, `"Read"`, `"Write"`.
2.  **Capability:** e.g., `Capability.EDIT`.
3.  **Wildcard:** `"*"` matches everything.
4.  **Arg Pattern:** An optional `fnmatch` glob matched against salient arguments — the shared path-key list (`path`, `file`/`filePath`, `filename`/`fileName`, `dir`/`directoryPath`, `root`/`rootPath`, `source`/`sourcePath`, `dst`/`destinationPath`, `target`/`targetPath`, `worktreePath`, and the snake/camel variants of each; see `zrb.llm.capabilities.permission.policy.PATH_ARG_KEYS`, the same list the sandbox gate checks) plus `command`, `cmd`, `pattern`, `url`, `agent_name`. `*` also matches `/`, so `**/.env` matches `/repo/.env` but not a bare relative `.env`. The pattern is matched against the arguments of the call being decided, at every point the policy is consulted — so an `arg_pattern` `ASK` is a [Strict ASK](#strict-ask-yolo-override) for the calls it matches, and a call it does not match falls through to the later rules. One exception, for a `DENY` rule only: a call that carries arguments but none this layer can judge fails **closed** — no salient key carries a string, or a path-like string sits under an unrecognized path-shaped key (`unknownPath`, a plugin's `sourcePath`) while a recognized argument like `command` makes the call look judged. The call is denied and a warning is logged instead of falling through to a later `ALLOW`; prose arguments (`purpose`, `new_text`) are not paths, so a slash inside them does not trigger this. A call with no arguments at all still falls through: there is nothing in it for the pattern to describe.

---

## The Precedence Chain

When pydantic-ai requests a tool call, Zrb resolves the outcome using this priority order:

0.  **Always-Approve:** Tools that *are* the user interaction (e.g. `AskUserQuestion`) are auto-approved unconditionally — gating them behind a prompt is meaningless, since approval would render *before* the question itself. A tool opts in by self-registering via `register_always_auto_approve(...)`, so the guarantee travels with the tool and holds in every path (main agent, sub-agents, web), independent of any policy list below.
1.  **Tool Policy:** Argument-level rules registered in code (`auto_approve("Read")`, command validators). A match is final. Writing your own: [Customizing Tool Approval](tool-approval.md#skipping-the-prompt-tool-policies).
2.  **Permission Policy:** If a rule matches, its action is final — `ALLOW` approves, `DENY` blocks, and `ASK` is a *hard* ask: it does not prompt here, it removes the YOLO shortcut below so the call must reach a human. In a non-interactive run (`--interactive false`) a hard `ASK` cannot reach a human, so it is settled here: `ExitPlanMode` is approved and any other `ASK`ed tool is denied.
2b. **Default-Approve:** tools zrb ships whose blast radius is already bounded — the memory verbs (`SearchMemory`, `Remember`, `Forget`), `ReadToolResult`, `SendMessageToSubagent` / `SendMessageToParent`, and `EnterWorktree` — are approved here, so a run does not stop to ask about them. A tool can also be approved per argument rather than wholesale: `LspRenameSymbol` only when `dry_run` is true. The level sits *below* the ruleset on purpose: a rule's `ASK` or `DENY` still wins, and a `PreToolUse` hook's `ask` still forces the prompt. A tool opts in via `register_default_auto_approve(...)` (or `register_default_auto_approve_if(...)` for the argument case), which `apply_common_tools` does, so the default travels with the tool surface rather than with one runner's policy list. See [ADR-0055](../adr/adr-0055.md).
3.  **YOLO Toggle:** If YOLO is ON, the call is approved.
3b. **Shell judge:** with `LLM_SHELL_JUDGE_ENABLED` on, one small model reads the command, the working directory, the sandbox flag and the repository's uncommitted-file count, and writes one line for the prompt — `safe`, `caution`, `dangerous`, or `unknown` when it could not finish. It skips the prompt only when `LLM_SHELL_JUDGE_AUTO_APPROVE_ENABLED` is also on *and* the verdict is `safe` with a reason *and* no rule of yours said ask *and* the call is not asking to leave the sandbox. `caution`, `dangerous` and `unknown` all still prompt, and a judge that failed says the command went unjudged rather than passing it. It is an annotation, never a security boundary — that is the [sandbox](sandbox.md). Inside a conversation `/judge` switches the consultation for that session alone — read per command, so a flip reaches a turn already running — and never the auto-approve half. The two knobs are in [LLM Tools & Extensions](../configuration/llm-tools.md#shell-command-judge); [ADR-0111](../adr/adr-0111.md) records why it is built first and placed here.
4.  **`PermissionRequest` hook:** fires now that the call will prompt; a [hook](hooks.md) may allow or deny it. The judge above has already settled the call, so a prompt its verdict removed is never announced — the event's contract is that a person is about to be asked.
5.  **Approval Channel:** Remote/multi-channel handlers.
6.  **CLI Fallback:** User is prompted in the terminal.

When the approval channel or the CLI fallback produces an answer, the observe-only `PermissionResolved` hook fires once that answer is known. It cannot change the decision; a call approved by an earlier level fires nothing because nobody was asked.

A permission-policy `DENY` is additionally enforced at execution time, so it holds even for a call that an earlier level approved.

---

## Strict ASK (YOLO Override)

A critical security feature of the system is the **Strict ASK** behavior.

If a Permission Policy explicitly returns `ASK` for a tool call, the system **ignores the YOLO toggle** and forces a manual confirmation. This ensures that high-risk transitions (like exiting [Plan Mode](./plan-mode.md)) can never be automated away by a model.

---

## Configuration

You can set the default policy globally or per-task.

### Global Configuration

```bash
export ZRB_LLM_PERMISSIONS="read:allow,edit:ask,execute:ask,*:deny"
```

The value is a comma- or semicolon-separated list of `key:action` rules, or one bare `allow`, `ask` or `deny` for every tool. An entry without a `:` is skipped. An action other than `allow`, `ask` or `deny` raises `ValueError` in `Rule.__post_init__`, so a misspelled `deny` fails fast instead of silently loosening the policy.

### Gating the built-in `zrb llm chat`

To constrain the chat task that `zrb llm chat` runs, set `permissions` on the built-in `llm_chat` task in your `zrb_init.py`:

```python
from zrb.builtin.llm.chat import llm_chat

llm_chat.permissions = my_policy
```

`permissions` is a read/write property, so this also works to change the policy after construction on any task.

### Per-Task Configuration

Both `LLMTask` and `LLMChatTask` accept a `permissions` argument — pass the policy directly when you define your own task:

```python
from zrb import LLMChatTask, LLMTask, cli
from zrb.llm.presentation.ui import UIConfig

safe_task = cli.add_task(
    LLMTask(
        name="safe-single-shot",
        permissions=my_policy,
    )
)

safe_chat = cli.add_task(
    LLMChatTask(
        name="safe-chat",
        permissions=my_policy,
        ui_config=UIConfig(greeting="I'm operating under a strict permission policy."),
    )
)
```

Run a custom task by its own name (`zrb safe-chat`), not `zrb llm chat` — the latter runs the built-in `llm_chat` covered above.

Or set the default for every task via environment variable:

```bash
export ZRB_LLM_PERMISSIONS="read:allow,edit:ask,execute:ask,*:deny"
zrb llm chat
```

**Precedence:** the explicit `permissions` argument wins over `ZRB_LLM_PERMISSIONS`, which wins over the ambient policy a parent run set (how sub-agents inherit their parent's policy). Plan Mode's read-only preset overrides all of them while it is active.

### Advanced: the ambient policy ContextVar

Under the hood every policy resolves to the `current_permission_policy` ContextVar, which each tool call reads via `get_effective_policy()`. The `permissions=` argument is the normal way to set it. For dynamic cases — e.g. choosing a policy at runtime based on live state — scope it with the `permission_policy` context manager from `zrb.llm.capabilities.permission.state`:

```python
from zrb.llm.capabilities.permission.state import permission_policy

with permission_policy(my_dynamic_policy):
    ...  # policy is guaranteed to unwind here, even on exception
```

The explicit `permissions=` argument, when given, takes precedence over a value set this way.

To build a policy from the same shapes `permissions=` and `ZRB_LLM_PERMISSIONS` accept, call `resolve_policy` from `zrb.llm.capabilities.permission`. It takes a `PermissionPolicy`, a shorthand (`"ask"`), a `"key:action"` list string (`"edit:deny,Shell:ask,*:allow"`), or a list of `Rule`s or `{"key", "action", "arg_pattern"}` dicts. `None` or `""` returns `None`, meaning nothing is constrained. An action must be exactly `allow`, `ask` or `deny`; an unrecognised one raises `ValueError` instead of falling through to the next rule, so a typo cannot silently loosen the policy.

### Debugging decisions

With `ZRB_LOGGING_LEVEL=DEBUG`, the permission-policy layer logs one JSON `policy_decision` event per tool call (its decision and the tool name), and the [sandbox](sandbox.md) logs one per shell command it wraps. Tool arguments are never logged. Code of your own that decides approvals, such as a custom approval channel, can emit the same event with `record_policy_decision(layer=..., decision=..., tool_name=..., reason=...)` from `zrb.llm.capabilities.permission`.

---
🔖 [Documentation Home](../README.md) > [LLM](./) > Permission Policy
