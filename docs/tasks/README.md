🔖 [Documentation Home](../README.md) > Tasks

# Tasks

How to write tasks and pipelines: define a unit of work, wire it to others, give it inputs and settings, and run it from the CLI, the web UI or Python. Start here to find the page for what you are doing.

## Table of Contents

- [What is the mental model?](#what-is-the-mental-model)
- [Which page do I read?](#which-page-do-i-read)
- [How do I extend zrb with my own tasks?](#how-do-i-extend-zrb-with-my-own-tasks)
- [Related](#related)

## What is the mental model?

- **Task.** The unit of work: a shell command, a Python function, a server, an LLM call. Every task type is a `BaseTask`. → [Defining tasks](defining-tasks.md)
- **Group and CLI.** Every task you register becomes a command. Groups nest commands into `zrb docker build`. → [CLI and groups](cli-and-groups.md)
- **Inputs and envs.** Inputs are per-run values (flags, prompts). Envs are configuration the task reads. Both are inherited from upstreams. → [Inputs](inputs.md), [Environments](environments.md)
- **Dependencies.** `upstream`, `successor` and `fallback` wire tasks into a graph that runs in one session, with conditions and retries. → [Dependencies and flow](dependencies-and-flow.md)
- **Context and XCom.** A running task receives `ctx`. Tasks hand values to each other through XCom queues. → [Context and XCom](context-and-xcom.md)

New to zrb? Do the [first pipeline tutorial](../get-started/first-pipeline.md) first, then come back here.

## Which page do I read?

**Concepts**

| Page | Read it when |
| --- | --- |
| [Defining tasks](defining-tasks.md) | You are writing your first task, or want the parameters every task takes |
| [Dependencies and flow](dependencies-and-flow.md) | One task must wait for, follow, or recover from another, or you want to run a task from Python |
| [CLI and groups](cli-and-groups.md) | You want to organize, rename, override or remove commands |
| [Inputs](inputs.md) | A task needs values that change per run |
| [Environments](environments.md) | A task needs configuration or secrets from the OS, a map or a `.env` file |
| [Context and XCom](context-and-xcom.md) | You need `ctx`, templates with `Tpl`, or to pass a value between tasks |

**Task types**

| Page | Read it when |
| --- | --- |
| [Python and shell tasks](python-and-shell-tasks.md) | You run Python code (`Task`) or a shell command (`CmdTask`) |
| [Custom tasks](custom-tasks.md) | No built-in type fits and you want a reusable one |
| [Readiness checks](readiness-checks.md) | A task starts a server and others must wait until it answers |
| [Triggers and schedulers](triggers-and-schedulers.md) | A task must run on an event or on a cron schedule |
| [File operations](file-operations.md) | You generate files from templates (`Scaffolder`) or sync directories (`RsyncTask`) |
| [Built-in tasks](builtin-tasks.md) | You look for a ready-made command: git, hashing, JSON, HTTP, remote hosts |

**Testing**

| Page | Read it when |
| --- | --- |
| [Testing tasks](testing-tasks.md) | You want `pytest` coverage for your tasks and pipelines |

Running the examples is the quickest way to see a page in action: [basic-task](../../examples/basic-task/README.md), [cmd-task](../../examples/cmd-task/README.md), [async-task](../../examples/async-task/README.md), [task-dependencies](../../examples/task-dependencies/README.md), [task-groups](../../examples/task-groups/README.md) and [trigger-scheduler](../../examples/trigger-scheduler/README.md).

## How do I extend zrb with my own tasks?

Start from the smallest extension that works, and move up only when it stops fitting.

- **A function becomes a task** with `@make_task`, or `Task(action=...)` for an inline lambda. → [Defining tasks](defining-tasks.md)
- **A reusable task type** is a `BaseTask` subclass that overrides `_exec_action`. Readiness checks, triggers and scheduled jobs are built this way. → [Custom tasks](custom-tasks.md), [Readiness checks](readiness-checks.md)
- **A custom input type** is a `BaseInput` subclass, and a **custom env source** is an `AnyEnv` subclass. → [Inputs](inputs.md#how-do-i-write-my-own-input-type), [Environments](environments.md#how-do-i-load-variables-from-another-source)
- **A reaction to events or time** is a `BaseTrigger` or `Scheduler` with a `Callback`. Subclass `AnyCallback` for behavior a `Callback` cannot express. → [Triggers and schedulers](triggers-and-schedulers.md)
- **A reshaped CLI** uses your own groups, aliases and overrides of built-ins. → [CLI and groups](cli-and-groups.md)
- **An agent inside a pipeline** is an `LLMTask`, an ordinary task that sits between deterministic steps. → [LLM tasks](../agent/llm-tasks.md)

The [extension map](../extending-zrb.md) lists every extension point in zrb, across tasks, the agent and the operations tooling.

## Related

- [Documentation Home](../README.md) — every section of the docs
- [Extending zrb](../extending-zrb.md) — "I want to change X" mapped to the extension point, page and example
- [Your first pipeline](../get-started/first-pipeline.md) — the tutorial for this section
- [Agent docs](../agent/README.md) — the agent as a task, and everything around `zrb llm chat`
- [Operations](../operations/README.md) — serve tasks in the web UI, run them in CI, ship them under your own name
- [Configuration](../configuration/env-vars.md) — zrb's own settings, as opposed to the `Env` your tasks read
- [Architecture: Task model](../architecture/1-spine/task-model.md) — how the task family is built, for contributors

---

🔖 [Documentation Home](../README.md) > Tasks
