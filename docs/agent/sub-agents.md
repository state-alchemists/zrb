🔖 [Documentation Home](../README.md) > [Agent](README.md) > Sub-agents

# Sub-agents

A sub-agent is a second agent the main agent hands a piece of work to: a research sweep, a review, a batch of edits. It runs its own loop with its own context and tool list, and reports back one result, which keeps the main conversation clean. Read this page to write one, decide where it lives, and control how the main agent delegates. It is the home of zrb's `AGENT.md` format, and it reads Claude Code's `agents/*.md` files unchanged.

## Table of Contents

- [When should I use a sub-agent?](#when-should-i-use-a-sub-agent)
- [Write your first sub-agent](#write-your-first-sub-agent)
- [The agent file](#the-agent-file)
- [Where do sub-agents live?](#where-do-sub-agents-live)
- [How does the main agent delegate?](#how-does-the-main-agent-delegate)
- [What can a sub-agent do and not do?](#what-can-a-sub-agent-do-and-not-do)
- [Write a sub-agent in Python, or register one from `zrb_init.py`](#write-a-sub-agent-in-python-or-register-one-from-zrb_initpy)
- [Which sub-agents ship with zrb?](#which-sub-agents-ship-with-zrb)
- [Related](#related)

## When should I use a sub-agent?

Delegate when the units of work are separable:

- they can run **in parallel**,
- the result wants a **fresh context** (a diff or a claim checked cold),
- or there are **three or more**, each with a deliverable.

One voice, one decision, one file, or a chain where each step needs the last one stays inline. Free context is never a reason to keep a separable unit.

| You want… | Use |
| --- | --- |
| A worker with its own context, prompt and tool allowlist | **A sub-agent** |
| A method the agent follows inside its own conversation | A [skill](skills.md) (a skill can also run forked in a sub-agent with `context: fork`) |
| A new ability to act | A [tool](tools.md) |
| To talk to another chat you already have open | [Session Messaging](session-messaging.md) |

## Write your first sub-agent

Create `.zrb/agents/sql-reviewer.agent.md` in your project (the tested version is [Recipes → Add a sub-agent](recipes.md#add-a-sub-agent)):

```markdown
---
name: sql-reviewer
description: Read-only. Reviews SQL migrations for locking and data-loss risks.
tools: [Read, Grep, Glob]
---
You review SQL migrations. List each risk with the file it comes from.
```

The main agent now sees `sql-reviewer` in its roster and can delegate to it with `DelegateToAgent`. The file body is the sub-agent's own system prompt.

- **The description decides routing.** The main model reads it to choose between agents, so say what the agent is for, when to pick it, and what it will *not* do ("Read-only" here).
- **A small tool list is a safety feature.** A read-only agent cannot change anything by accident.

## The agent file

A sub-agent is an `AGENT.md`, any `*.agent.md`, or, as in Claude Code, any plain `*.md` file directly inside an `agents/` directory (except `README.md`). YAML frontmatter defines it:

> **`AGENT.md` is not `AGENTS.md`.** One letter apart, nothing else in common: `AGENTS.md` at a repository root is the project's standing instructions, inlined once into the system prompt ([Prompts](prompts.md)); `AGENT.md`, or any `*.agent.md`, is one worker inside an `agents/` directory that the main agent may delegate to.

| Field | Meaning |
| --- | --- |
| `name` | How the agent is addressed. Without frontmatter, zrb uses the first `#` heading, else the directory name, and the whole file is the system prompt |
| `description` | What the agent is for; `DelegateToAgent` shows it to the delegating model |
| `model` | Model for this agent. Defaults to the delegating task's model |
| `tools` | Allowlist of tool names. Empty means the default surface |
| `disallowedTools` | Denylist, subtracted after `tools` |
| `inherit_sections` | Prompt sections copied from the delegating task (list or comma-separated string). Omitted inherits the default set, `[]` inherits none |

- **`tools` and `disallowedTools` take a YAML list (`[Read, Glob]`) or a comma-separated string (`Read, Glob, Grep`).**
- **Use zrb's tool names.** `Read`, `Write`, `Edit`, `Grep`, `Glob`, `Shell`, … Claude's `Bash` is accepted as an alias for `Shell`, and a name that matches no tool is silently dropped. The spec this follows is [Claude Code's sub-agent frontmatter](https://code.claude.com/docs/en/sub-agents#supported-frontmatter-fields).
- **The body is the agent's mandate.** Write it as instructions to that agent: its job, its limits, what to return.

## Where do sub-agents live?

| You want the agent available… | Put it in |
| --- | --- |
| In one project | `.zrb/agents/` or `.claude/agents/` (zrb walks from the filesystem root down to the current directory) |
| In every project you open | `~/.zrb/agents/` or `~/.claude/agents/` |
| Through a plugin | the plugin's `agents/` directory ([Plugins](plugins.md)) |
| From a directory you name | `ZRB_LLM_EXTRA_AGENT_DIRS` |

- **The nearest directory wins a name clash.** A manual registration in `zrb_init.py` wins over a discovered file. The full order is in [Search Priority](../configuration/llm-tools.md#search-priority).
- **Core agents come first in the roster.** They are listed before optional ones in the `AVAILABLE AGENTS` roster and in `SearchAgent` results.
- **Claude Code's agents load as they are.** Point `ZRB_LLM_CONFIG_DIR_NAMES` at `$CLAUDE_CONFIG_DIR` the way [Skills](skills.md#where-do-skills-live) describes.

## How does the main agent delegate?

The delegation tools belong to the built-in chat, for the main agent only:

| Tool | Does |
| --- | --- |
| `DelegateToAgent` | Delegate a task to a named agent. `tasks=[{...}, ...]` fans several out at once; each task may set `isolate_worktree: true` to run in its own git worktree. `background=true` returns a handle immediately instead of holding the turn |
| `GetDelegationResult` | Poll a background delegation's handle for its result |
| `SearchAgent` | Find agents by name or description keywords, for an agent that is not on the roster |
| `SendMessageToSubagent` | Message a running or idle sub-agent. It sees who sent it |
| `SendMessageToParent` | Given to a sub-agent built from a prompt-based definition, so it can message the main agent without ending its run |

- **Concurrency is paced, not rejected.** `LLM_MAX_PARALLEL_DELEGATIONS` (default 10; `0` disables) caps parallel tasks, and larger batches wait their turn.
- **The roster is capped.** `DelegateToAgent` lists the first `LLM_MAX_AGENTS_IN_ROSTER` agents; `SearchAgent` finds the rest.
- **Messages are bounded.** `LLM_AGENT_MESSAGE_LIMIT` (default 20) caps the messages the main agent and one sub-agent may exchange, so two agents cannot answer each other forever. Human messages do not count.
- **You can talk to a finished sub-agent.** Open it in the TUI and send it another message, long after the parent's turn ended. Its transcript is saved under `subagent/<agent-type>/` (`ZRB_LLM_SUBAGENT_HISTORY_RETAIN`), and `/load` re-registers saved ones as idle sessions.

## What can a sub-agent do and not do?

- **It never has more authority than its parent.** It inherits the parent's permission policy and approval setting (yolo), so a child cannot auto-approve what its parent would have asked about. See [Permission Policy](permissions.md).
- **It cannot delegate again.** Sub-agents never get the delegation tools, so work does not fan out without bound. The `minimal` prompt profile drops them for the main agent too.
- **Its tools are what you list.** A definition with no `tools` gets the default surface; `disallowedTools` removes from it. A ready-made `agent_instance` or `agent_factory` (below) is used as is.

Design rationale and the invariants behind these rules: [Sub-agents architecture](../architecture/2-extension-surface/sub-agents.md).

## Write a sub-agent in Python, or register one from `zrb_init.py`

A Python agent is an `AGENT.py` (or `*.agent.py`) module that exposes one of:

- `agent` or `AGENT` as a `SubAgentDefinition`, which is the full control,
- `agent` or `AGENT` as a ready pydantic-ai `Agent`, named after its directory,
- a `get_agent()` function that builds the agent per run.

```python
# .zrb/agents/sql-reviewer/AGENT.py
from zrb.llm.orchestration.subagent.definition import SubAgentDefinition

agent = SubAgentDefinition(
    name="sql-reviewer",
    path=".",
    description="Read-only. Reviews SQL migrations for locking and data-loss risks.",
    system_prompt="You review SQL migrations. List each risk with the file it comes from.",
    tools=["Read", "Grep", "Glob"],
)
```

To register one without a file, add it to the shared registry from `zrb_init.py`:

```python
from zrb import sub_agent_registry
from zrb.llm.orchestration.subagent.definition import SubAgentDefinition

sub_agent_registry.add_agent(
    SubAgentDefinition(name="my-agent", path=".", description="...", system_prompt="...")
)
```

A definition given as a ready `agent_instance` or `agent_factory` is used as is: it does not get `SendMessageToParent`, and its task configuration cannot be rebuilt for a resumed session. The manager methods (`add_agent`, `set_agents`, `remove_agent`, `create_agent`, `create_llm_chat_task`, `scan`, `reload`) are in [LLM Component Registries](component-registries.md#manager-and-registry-methods).

## Which sub-agents ship with zrb?

- **`generalist`** (core, always available): can write, has the full tool set. Use it when the delegated work must produce or modify something on disk, or a large context-heavy job both reads and writes.
- **`code-reviewer`** (optional): read-only verdict on code that exists, with severity-rated findings.
- **`researcher`** (optional): read-only, gathers what is not in the main context and returns a report.

Optional agents load by default and turn off with `ZRB_LLM_BUILTIN_AGENTS_ENABLED=off`; `generalist` stays. `ZRB_LLM_AGENTS="debugger,build-dispatcher"` narrows the visible roster to the named agents (empty means all). Setting details: [Skill & Agent Search Configuration](../configuration/llm-tools.md#skill--agent-search-configuration).

## Related

- [Recipes → Add a sub-agent](recipes.md#add-a-sub-agent): the tested snippet
- [Skills](skills.md): the sibling extension point, with the same file conventions
- [Tools](tools.md): the delegation tools in the full tool list, and how tools resolve by name for sub-agents
- [Permission Policy](permissions.md): how a child inherits its parent's policy
- [Hooks](hooks.md): `SubagentStop` and friends
- [Session Messaging](session-messaging.md): messages between top-level sessions, not parent and child
- [Claude Code Compatibility](claude-compatibility.md): the compatibility matrix for `AGENT.md`
- [Plugins](plugins.md): ship sub-agents in a plugin
- [LLM Component Registries](component-registries.md): `sub_agent_registry`, `SubAgentManager` and the `ZRB_LLM_AGENTS` twin
- [Sub-agents architecture](../architecture/2-extension-surface/sub-agents.md): the design behind delegation
- [Programming the Agent](llm-tasks.md): the task-level controls of the same agent
- [Models](models.md): give a sub-agent its own model
- [LLMChatTask API Reference](llmchat-task-reference.md): builder methods on the chat that delegates

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Sub-agents
