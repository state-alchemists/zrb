🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > The System

# The System

> **Tier 0 · System** · Code: `src/zrb/` · Read first: this is the first page

Zrb runs tasks you write in Python, from a terminal or from a browser, and one of those tasks is a coding agent you can talk to. The one idea to take away: there is a single task engine, and everything else is a way to start a task or something a task can reach into.

## Table of Contents

- [Design](#design)
  - [The problem](#the-problem)
  - [Principles](#principles)
  - [Invariants](#invariants)
- [Realization](#realization)
  - [The parts](#the-parts)
  - [How it runs](#how-it-runs)
  - [Variations](#variations)
  - [Change it here](#change-it-here)
- [See Also](#see-also)

## Design

### The problem

- **Two very different workloads share one tool.** Deterministic pipelines (build, test, deploy) and an open-ended agent loop both have to feel native.
- **Work is mostly waiting** — on processes, services and LLM streams — and it nests deeply: runner, task, action, agent, tool, sub-agent.
- **The same automation must run from a shell and from a browser** without being written twice.
- **The agent acts on the real machine.** Whatever it reads, edits or runs must pass checks the user controls.
- **Startup time matters.** `zrb --help` must not pay for an LLM framework or a web server it will not use.

### Principles

1. **One task definition, several runners.** A task does not know who started it. The CLI and the web server both resolve a path in the same group tree and call the same run method, so they share one engine and one set of state objects. → [ADR-0025](../../adr/adr-0025.md)

2. **Async all the way down.** The engine is built on `asyncio`, so independent tasks, streams and tool calls run concurrently and Ctrl+C unwinds through cancellation. → [ADR-0003](../../adr/adr-0003.md)

3. **Three tiers of state.** A run has shared data (inputs, envs, XCom), a session (the graph and every task's status), and a per-task context. Each object has one owner and one lifetime. → [ADR-0018](../../adr/adr-0018.md)

4. **Ambient state travels in context variables.** The current task context, UI, permission policy and the like are set once and read where needed, instead of being threaded through every signature. A sub-agent inherits them for free. → [ADR-0004](../../adr/adr-0004.md)

5. **Heavy dependencies load only when used.** The agent framework, the web framework and other extras are imported lazily, and every deferred import states why. → [ADR-0031](../../adr/adr-0031.md)

### Invariants

These hold across the whole system. Each subsystem's own invariants live on its page — the diamond rule on [Task Execution](../1-spine/task-execution.md), the deny rule on [Tool Call & Approval](../3-peripheral-flow/tool-call-approval.md), the capability tags on [Tools](../2-extension-surface/tools.md), the bind check on [Web Requests](../3-peripheral-flow/web-requests.md). Each one below fails silently if broken: the code keeps running and does the wrong thing.

| Must stay true | If it breaks | Pinned by |
| --- | --- | --- |
| `import zrb` declares no pydantic model | Every command, even `--help`, pays for pydantic's schema machinery | `test/architecture/test_eager_pydantic_models.py::test_importing_zrb_declares_no_pydantic_model` |
| `import zrb` loads no `zrb.*` submodule, and the entry point still registers every built-in task | Every caller pays for the agent stack; or `zrb --help` silently loses the built-in tasks | `test/architecture/test_facade_import_cost.py` |
| Importing the built-ins loads no `zrb.llm` module, and the CLI still lists the chat task | Every command pays for the agent stack; or `llm chat` silently leaves `--help` | `test/architecture/test_builtin_lazy_llm_task.py` |
| Every built-in task module is wired into the CLI | A shipped task never appears in `zrb` | `test/builtin/test_registration_completeness.py::test_every_task_module_on_disk_is_wired_into_the_cli` |
| Every `pydantic_ai.Agent` zrb builds goes through `create_agent`; an `Agent` or `agent_factory` the user supplies is used as given | A second agent path skips the tool wrapper, and with it the permission and sandbox checks | **unpinned** |

## Realization

### The parts

```mermaid
flowchart TD
    Shell([zrb command]) --> Cli[Cli.run]
    Http([HTTP request]) --> Web[create_web_app routes]
    Cli --> Task[BaseTask.run / async_run]
    Web --> Task
    Task --> Session[Session]
    Task -->|one kind of task| Chat[LLMChatTask]
    Chat --> Agent[run_agent]
    Agent --> Ext[tools, UI, prompts, hooks]
```

| Part | Where | What it is responsible for |
| --- | --- | --- |
| `serve_cli` | `src/zrb/__main__.py` | The `zrb` console script: loads every `zrb_init.py`, then hands `argv` to the CLI |
| `Cli` | `src/zrb/runner/cli.py` | The root group: resolves `argv` to a task or group and runs it |
| `create_web_app` | `src/zrb/runner/web_app.py` | The web runner: pages, the task-run API and the chat API |
| `BaseTask` | `src/zrb/task/base/` | The engine: graph walk, readiness, retries, fallbacks — see [The Task Model](../1-spine/task-model.md) and [Task Execution](../1-spine/task-execution.md) |
| `SharedContext`, `Session`, `Context` | `src/zrb/context/`, `src/zrb/session/` | The three tiers of state for one run |
| `LLMTask`, `LLMChatTask` | `src/zrb/llm/orchestration/task/` | Tasks that build and drive an agent |
| `run_agent` | `src/zrb/llm/engine/agent/run/runner.py` | One agent turn: model, tool calls, history — see [The LLM Turn](../1-spine/llm-turn.md) |
| `create_agent` | `src/zrb/llm/engine/agent/common.py` | Where zrb builds every `pydantic_ai.Agent`, wrapping every tool call in the safety checks |
| `CFG` | `src/zrb/config/` | Every setting, read from the environment when used |
| `src/zrb/contextvars.py` | `src/zrb/contextvars.py` | The index of every ambient `ContextVar`, its owning module and its typed wrapper — see [Context Propagation](../../technical-specs/context-propagation.md) |

### How it runs

**From the shell.** `serve_cli` loads your `zrb_init.py` files, which register tasks on the `Cli` group tree. `Cli.run` splits `argv` into a path and options, finds the task, creates a `Session`, and calls `task.run`. If the path ends at a group, it prints the group's help instead.

**Inside the engine.** `run` starts an event loop, finds the root tasks the target depends on, and runs each chain. A task runs when every upstream is ready or skipped; its result goes into XCom under its name; then its downstreams get their turn. [Task Execution](../1-spine/task-execution.md) walks through it.

**When the task is the agent.** `zrb llm chat` is an `LLMChatTask`. For each message it runs an inner `LLMTask`, which builds an agent through `create_agent` and calls `run_agent`. The agent reaches the world only through tools, every tool call passes the permission and sandbox checks, and the UI, prompt and hooks are extension points around that loop. [The LLM Turn](../1-spine/llm-turn.md) walks through it.

**The gates on a tool call.** Every tool call the model makes passes the same gates, in this order. Each has its own page:

| Gate | When it runs | Where it is explained |
| --- | --- | --- |
| Approval: `PreToolUse` hook, tool policies, permission rules, yolo, then a person | Only for a call the rules or yolo hold for approval | [Tool Call & Approval](../3-peripheral-flow/tool-call-approval.md) |
| `PreToolUse` hook | At the execution checkpoint, for a call that was not held for approval (a held call already fired it there) | [Hooks](../2-extension-surface/hooks.md) |
| `permission_gate` | At the checkpoint: a denied call never runs, whatever approved it | [Tools](../2-extension-surface/tools.md) |
| `sandbox_gate` and the OS sandbox | At the checkpoint, when the sandbox is on | [Sandbox Enforcement](../3-peripheral-flow/sandbox-enforcement.md) |

**From the browser.** `zrb server start` is itself a task. It serves `create_web_app`, whose routes resolve a URL in the same group tree and call `async_run` on the task — see [Web Requests](../3-peripheral-flow/web-requests.md).

### Variations

| Case | Where it is decided | What is different |
| --- | --- | --- |
| A task called from Python | `BaseTask.run` / `BaseTask.async_run` | No runner at all; a new `Session` is created when none is passed |
| A task started from the web | `serve_task_session_api` | Scheduled in the background; the request returns a session name at once |
| A one-shot LLM call inside a pipeline | `LLMTask` | Same agent loop with no interactive UI |
| A sub-agent | `src/zrb/llm/orchestration/subagent/` | A child agent run that inherits the parent's ambient state — see [Sub-agents](../2-extension-surface/sub-agents.md) |
| Built-in tasks switched off | `CFG.BUILTIN_TASKS_ENABLED` | Only your own tasks appear under `zrb` |

### Change it here

Most changes land on one of the Tier 2 pages:

| To… | Open | Then run |
| --- | --- | --- |
| Add or change a tool — [Tools](../2-extension-surface/tools.md) | `src/zrb/llm/capabilities/tool/`, `src/zrb/llm/engine/agent/tool_seed.py` | `test/llm/capabilities/tool/` |
| Change what the terminal shows — [UI](../2-extension-surface/ui.md) | `src/zrb/llm/presentation/ui/` | `test/llm/presentation/ui/` |
| Change the system prompt — [Prompts](../2-extension-surface/prompts.md) | `src/zrb/llm/capabilities/prompt/` | `test/llm/capabilities/prompt/` |
| Add or change a hook — [Hooks](../2-extension-surface/hooks.md) | `src/zrb/llm/capabilities/hook/` | `test/llm/capabilities/hook/` |
| Add a setting — [Config](../2-extension-surface/config.md) | `src/zrb/config/mixins/` | `test/config/` |
| Change delegation — [Sub-agents](../2-extension-surface/sub-agents.md) | `src/zrb/llm/orchestration/subagent/` | `test/llm/orchestration/subagent/` |

For anything else — the engine, the web, history, the sandbox — or when you start from a symptom, use the [Change Map](../change-map.md).

## See Also

- [Bootstrap](bootstrap.md) — what runs at import, and the order `zrb llm chat` starts in
- [Task Execution](../1-spine/task-execution.md) — the deterministic runtime, end to end
- [The LLM Turn](../1-spine/llm-turn.md) — the agentic runtime, end to end
- [Change Map](../change-map.md) — an intent or a symptom to the file that decides it
- [Context Propagation](../../technical-specs/context-propagation.md) — the context-variable layers
- [Architecture, Philosophy & Conventions](../../contributing/architecture.md) — the why behind the shape
- [Framework Conventions](../../contributing/framework-conventions.md) — the enforced code rules (R1–R13)

🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > The System
