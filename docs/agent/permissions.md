🔖 [Documentation Home](../README.md) > [Agent](README.md) > Permissions

# Permissions

Decide which tools the agent may call, and under what conditions: allow, deny or ask. This page covers *what is allowed*. How a human is asked when the answer is "ask" is on [Approval](approval.md).

## Table of Contents

- [How permissions, sandbox and approval fit together](#how-permissions-sandbox-and-approval-fit-together)
- [Which rule should I write?](#which-rule-should-i-write)
- [Capabilities and tagging your own tools](#capabilities-and-tagging-your-own-tools)
- [Write a policy](#write-a-policy)
- [The precedence chain](#the-precedence-chain)
- [Strict ASK](#strict-ask)
- [Plan Mode](#plan-mode)
- [Set the policy](#set-the-policy)
- [Debug a decision](#debug-a-decision)
- [Related](#related)

## How permissions, sandbox and approval fit together

Three separate gates answer three separate questions:

| Gate | Question | Page |
| --- | --- | --- |
| Permission policy | Is this tool call allowed at all? | this page |
| Approval | If a person must agree, how are they asked and how is the answer read? | [Approval](approval.md) |
| Sandbox | If the call runs, what can it touch on the filesystem? | [Sandbox](sandbox.md) |

At execution time the permission gate and the sandbox gate (both in `src/zrb/llm/engine/agent/gates.py`) run back to back in the tool wrappers (`src/zrb/llm/engine/agent/tool_wrapper.py`): permission first, then sandbox. The permission policy controls *intent*; the sandbox controls *blast radius*. An agent stays inside the boundaries you set even when YOLO mode is on.

## Which rule should I write?

A rule names a tool (or a capability) and an action:

- **`ALLOW`**: the call is approved at once, for that case only.
- **`DENY`**: the call is blocked silently. The model gets a "Blocked" message; no prompt is shown.
- **`ASK`**: a person must approve. It is a [strict ask](#strict-ask): YOLO cannot skip it.

| I want to… | Write |
| --- | --- |
| Let the agent read anything | `Rule(Capability.READ, ALLOW)` |
| Never let it edit secrets | `Rule("Edit", DENY, arg_pattern="*.env")` |
| Always confirm shell commands | `Rule("Shell", ASK)` |
| Close everything I did not list | `Rule("*", DENY)` as the last rule |
| Make one tool's argument decide | a [tool policy](approval.md#skipping-the-prompt-tool-policies) |

## Capabilities and tagging your own tools

Every tool carries a `Capability` (defined in `src/zrb/llm/capabilities/permission/capability.py`). The built-in tools are tagged where they are defined under `src/zrb/llm/capabilities/tool/`.

| Capability | Meaning | Example tools |
| --- | --- | --- |
| `READ` | Pure-read operations | `Read`, `LS`, `Glob`, `Grep` |
| `EDIT` | Filesystem mutation | `Write`, `Edit` |
| `EXECUTE` | Arbitrary side effects | `Shell`, `RunZrbTask` |
| `NETWORK` | Outbound network access | `WebSearch`, `WebFetch` |
| `DELEGATE` | Spawning sub-agents | `DelegateToAgent` |
| `META` | Harness control | `TodoWrite`, `AskUserQuestion` |
| `UNKNOWN` | Untagged (third-party or MCP tools) | none |

A tool you add is `UNKNOWN` until you tag it. A rule such as `read:allow` never matches it, and [Plan Mode](#plan-mode) denies it. Tag the callable before you register it:

```python
from zrb.builtin.llm.chat import llm_chat
from zrb.llm.capabilities.permission import Capability, tag


def lookup_ticket(ticket_id: str) -> str:
    """Return a ticket's title and status."""
    ...


llm_chat.append_tool(tag(lookup_ticket, Capability.READ))
```

For a tool defined inside a toolset, where the original callable is not what zrb sees, put the tag in the definition's metadata instead: `metadata=capability_metadata(Capability.READ)`, also from `zrb.llm.capabilities.permission`.

## Write a policy

A `PermissionPolicy` is an ordered tuple of `Rule` objects. The first matching rule wins.

```python
from zrb.llm.capabilities.permission import ALLOW, ASK, DENY, Capability, PermissionPolicy, Rule

my_policy = PermissionPolicy(
    (
        Rule("Edit", DENY, arg_pattern="*.env"),
        Rule("Edit", DENY, arg_pattern="**/.git/**"),
        Rule(Capability.READ, ALLOW),
        Rule("Shell", ASK),
        Rule("*", DENY),
    )
)
```

A rule matches on:

- **Tool name**: exact, such as `"Shell"` or `"Read"`.
- **Capability**: such as `Capability.EDIT`.
- **Wildcard**: `"*"` matches everything.
- **Argument pattern** (optional): an `fnmatch` glob tested against the call's salient arguments. Those are the path-like keys (`path`, `file`, `filename`, `dir`, `root`, `src`/`source`, `dst`/`dest`/`destination`, `target`, `worktreePath`, in snake and camel case; the full list is `PATH_ARG_KEYS` in `src/zrb/llm/capabilities/permission/policy.py`) plus `command`, `cmd`, `pattern`, `url` and `agent_name`.

Details of argument patterns:

- `*` also matches `/`, so `**/.env` matches `/repo/.env` but not a bare relative `.env`.
- Matching runs at every consultation point. An `ASK` rule with an `arg_pattern` is a [strict ask](#strict-ask) for the calls it matches; calls it does not match fall through to later rules.
- **`DENY` rules fail closed.** A call whose arguments cannot be judged (no salient string key, or a path-like string under an unrecognized path-shaped key such as `unknownPath`) is denied with a warning instead of falling through to a later `ALLOW`. Prose arguments (`purpose`, `new_text`) and calls with no arguments still fall through.

## The precedence chain

When pydantic-ai asks for a tool call, zrb settles it at the first level that has an opinion:

0. **Always-approve.** Tools that *are* the user interaction (such as `AskUserQuestion`) are approved unconditionally; a prompt would appear before the question itself. A tool opts in with `register_always_auto_approve(...)`, so the guarantee travels with the tool in every path (main agent, sub-agents, web).
1. **Tool policy.** Argument-level rules registered in code (`auto_approve("Read")`, command validators). A match is final. See [Approval → Skipping the prompt](approval.md#skipping-the-prompt-tool-policies).
2. **Permission policy.** A matching rule is final. `ALLOW` approves and `DENY` blocks. `ASK` is a *hard* ask: it removes the YOLO shortcut below, so the call must reach a human. In a non-interactive run (`--interactive false`) a hard `ASK` cannot reach one, so it is settled here: `ExitPlanMode` is approved and any other asked tool is denied. A call that would write the MCP config file is a hard `ASK` here unless a rule denies it.
3. **Default-approve.** Tools zrb ships whose blast radius is already bounded are approved here so a run does not stop to ask. They are the memory verbs (`SearchMemory`, `Remember`, `Forget`), `ReadToolResult`, `SendMessageToSubagent` / `SendMessageToParent`, `ListSessions` / `SendMessageToSession` (the receiver runs a peer's message under its own approvals) and `EnterWorktree`. A tool can also be approved per argument: `LspRenameSymbol` only when `dry_run` is true. This level sits *below* the rules on purpose: a rule's `ASK` or `DENY` still wins, and a `PreToolUse` hook's `ask` still forces the prompt. A tool opts in with `register_default_auto_approve(...)` or `register_default_auto_approve_if(...)` ([Approval → Register approvals with a tool](approval.md#register-approvals-with-a-tool)).
4. **YOLO.** If YOLO is on, the call is approved.
5. **Shell judge.** With `LLM_SHELL_JUDGE_ENABLED` on, one small model reads the command, the working directory, the sandbox flag and the repository's uncommitted-file count, and writes one line for the prompt: `safe`, `caution`, `dangerous`, or `unknown` when it could not finish. It skips the prompt only when `LLM_SHELL_JUDGE_AUTO_APPROVE_ENABLED` is also on *and* the verdict is `safe` with a reason *and* no rule of yours said ask *and* the call is not asking to leave the sandbox. Every other verdict still prompts, and a judge that failed says the command went unjudged. It is an annotation, never a security boundary; that is the [sandbox](sandbox.md). In a conversation, `/judge` switches the consultation for that session alone (read per command, so a flip reaches a turn already running) and never the auto-approve half. Both knobs are in [LLM Tools → Shell command judge](../configuration/llm-tools.md#shell-command-judge).
6. **`PermissionRequest` hook.** Fires now that the call will prompt; a [hook](hooks.md) may allow or deny it. A prompt the judge removed is never announced, because the event's contract is that a person is about to be asked.
7. **Approval channel.** Remote or multi-channel handlers ([Approval → Approval channels](approval.md#send-the-prompt-somewhere-else-approval-channels)).
8. **CLI fallback.** The user is prompted in the terminal.

When the approval channel or the CLI fallback produces an answer, the observe-only `PermissionResolved` hook fires. It cannot change the decision. A call approved by an earlier level fires nothing, because nobody was asked.

A permission-policy `DENY` is also enforced at execution time, so it holds even for a call an earlier level approved.

```mermaid
graph TD
    A[LLM tool call] --> B{Tool policy or permission rule}
    B -->|DENY| C[Blocked: the model gets an error]
    B -->|ALLOW| D[Execute]
    B -->|ASK| E[Ask a person]
    B -->|no match| F{Default-approved, or YOLO on?}
    F -->|yes| D
    F -->|no| E
```

Design reasons for the order are in [ADR-0147](../adr/adr-0147.md).

## Strict ASK

If a permission rule returns `ASK` for a call, zrb ignores the YOLO toggle and forces a manual confirmation. High-risk transitions, such as leaving [Plan Mode](#plan-mode), can never be automated away by a model. A tool policy's `ToolApproved` is also ignored for that call; its `ToolDenied` still holds.

## Plan Mode

Plan Mode is a permission preset: a read-only discovery state in which the agent can read files, search the web and analyze code, but cannot change anything before you approve the plan.

While it is active the built-in `PLAN_MODE_POLICY` applies:

- **Allowed**: `READ`, `NETWORK` and `META` operations (including `TodoWrite`), except `ExitPlanMode`.
- **Denied**: `EDIT`, `EXECUTE` and `DELEGATE`, and any untagged (`UNKNOWN`) tool such as an MCP tool. So the agent cannot write or edit files, run `Shell`, run zrb tasks or spawn sub-agents.
- **Always asked**: `ExitPlanMode`. Exiting opens the execution gate, so it is a [strict ask](#strict-ask): you must approve the transition even with YOLO on, and you can review the proposed plan first. In a non-interactive run (`--interactive false`) there is no one to ask, so `ExitPlanMode` is approved automatically and every other approval-gated tool is denied.

Plan Mode is an ambient state carried in `ContextVar`s. While active, `get_effective_policy()` returns the stricter of `PLAN_MODE_POLICY` and any task-level or global policy (`DENY` over `ASK` over `ALLOW`, through `StrictestPermissionPolicy`). Entering Plan Mode narrows an agent and never widens it: a `network:deny`, `WebFetch:deny` or `Read(*.env*):deny` rule you set still holds.

### Turn it on and off

- **Slash command**: `/plan` toggles. The command name is `ZRB_LLM_UI_COMMAND_PLAN_TOGGLE` (default `/plan`); it prints `PLAN MODE: On` or `Off`.
- **Keyboard**: `Shift+Tab` (plain `Tab` on Termux) cycles `normal`, `accept-edits`, `plan`, then back to `normal`. `Ctrl+Y` toggles YOLO, which is unrelated to Plan Mode.
- **Model tool calls**: the model can call `EnterPlanMode` and `ExitPlanMode`. They set the mode (they do not toggle) and are registered only in interactive sessions.

The status bar shows the current mode as a badge (`normal`, `accept-edits`, `plan`, ...).

### Switch it from Python

A tool or hook can read or set the mode itself, the way `EnterPlanMode` does:

```python
from zrb.llm.capabilities.permission import AgentMode, get_current_agent_mode, set_current_agent_mode

if get_current_agent_mode() == AgentMode.BUILD:
    set_current_agent_mode(AgentMode.PLAN)
```

Call it from code running inside a turn: the change applies to that run and carries to the session's next turns. Called outside any run, it changes the process-wide default. A runnable setup is in [`examples/plan-mode`](../../examples/plan-mode/README.md).

## Set the policy

The policy can come from four places. Precedence, strongest first:

1. **Plan Mode's preset**, while active (it only ever narrows).
2. **The explicit `permissions` argument** on a task.
3. **`ZRB_LLM_PERMISSIONS`**.
4. **The ambient policy a parent run set**, which is how sub-agents inherit their parent's policy.

### From the environment

```bash
export ZRB_LLM_PERMISSIONS="read:allow,edit:ask,execute:ask,*:deny"
```

The value is a comma- or semicolon-separated list of `key:action` rules, or one bare `allow`, `ask` or `deny` for every tool. An entry without a `:` is skipped. An action other than `allow`, `ask` or `deny` raises `ValueError` in `Rule.__post_init__`, so a typo fails fast instead of silently loosening the policy.

### On the built-in chat

`permissions` is a read/write property, so you can change the policy of any task after construction:

```python
from zrb.builtin.llm.chat import llm_chat

llm_chat.permissions = my_policy
```

### On your own task

`LLMTask` and `LLMChatTask` both accept `permissions=`:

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

Run a custom task by its own name (`zrb safe-chat`). `zrb llm chat` runs the built-in `llm_chat`.

### Choose a policy at run time

Every policy resolves to the `current_permission_policy` ContextVar, which each tool call reads through `get_effective_policy()`. For a policy that depends on live state, scope it with the `permission_policy` context manager; it unwinds even on an exception:

```python
from zrb.llm.capabilities.permission.state import permission_policy

with permission_policy(my_dynamic_policy):
    ...
```

An explicit `permissions=` argument still wins over a value set this way.

To build a policy from the same shapes `permissions=` and `ZRB_LLM_PERMISSIONS` accept, call `resolve_policy` from `zrb.llm.capabilities.permission`. It takes:

- a `PermissionPolicy`,
- a shorthand (`"ask"`),
- a `"key:action"` list string (`"edit:deny,Shell:ask,*:allow"`),
- or a list of `Rule`s or `{"key", "action", "arg_pattern"}` dicts.

`None` or `""` returns `None`, meaning nothing is constrained. An unrecognized action raises `ValueError`.

## Debug a decision

With `ZRB_LOGGING_LEVEL=DEBUG`, the permission layer logs one JSON `policy_decision` event per tool call (its decision and the tool name), and the [sandbox](sandbox.md) logs one per shell command it wraps. Tool arguments are never logged. Your own code that decides approvals, such as a custom approval channel, can emit the same event with `record_policy_decision(layer=..., decision=..., tool_name=..., reason=...)` from `zrb.llm.capabilities.permission`.

## Related

- [`examples/permission-policy`](../../examples/permission-policy/README.md): a runnable policy
- [Approval](approval.md): how the prompt looks, how its answers are read, and how to send it to another channel
- [Sandbox](sandbox.md): what an approved call can touch on the filesystem
- [Hooks](hooks.md): `PreToolUse`, `PermissionRequest` and `PermissionResolved` can allow, deny or force a prompt
- [Chat](chat.md): the `/plan` and `/judge` commands and the YOLO toggle in the chat UI
- [LLM Tools & Extensions](../configuration/llm-tools.md): the shell-judge settings
- [Tool call approval architecture](../architecture/3-peripheral-flow/tool-call-approval.md): the code path behind the chain above
- [ADR-0147](../adr/adr-0147.md): why default-approve and the shell judge sit where they do
- [MCP](mcp.md): MCP tools are untagged until you tag them
- [LSP](lsp.md): `LspRenameSymbol` is approved per argument
- [Session Messaging](session-messaging.md): a peer's message runs under the receiver's own approvals
- [Plugins](plugins.md): a plugin tool needs a `Capability` tag
- [Choosing a harness](harness-comparison.md): when zrb fits, compared with other agent harnesses
- [LLMTask reference](llm-task-reference.md): every `LLMTask` parameter and method
- [LLM tasks](llm-tasks.md): program the agent in Python and put it in a pipeline
- [LLMChatTask reference](llmchat-task-reference.md): every `LLMChatTask` parameter and builder method
- [Recipes](recipes.md): common changes to `zrb llm chat`, each in a few lines
- [Sub-agents](sub-agents.md): hand a focused job to a specialist agent
- [Tools](tools.md): built-in tools and how to add your own

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Permissions
