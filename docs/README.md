🔖 [Zrb README](../README.md) > Documentation Home

# Zrb Documentation

Zrb scales from a one-line `zrb please` to a hundred-node pipeline with an agent in the middle. Pick the path that matches what you came for.

## Start here

| You are… | Read, in order |
|---|---|
| **New to zrb** | [Installation](get-started/installation.md) → [Verify: your first task](get-started/installation.md#3-verify-installation) → [First LLM chat](get-started/installation.md#first-llm-chat) |
| **Here for the agent** | [LLM docs index](agent/README.md) → [LLM Integration](agent/chat.md) → [LLM Recipes](agent/recipes.md) → [Programming the Agent](agent/llm-tasks.md) → [Permission Policy](agent/permissions.md) |
| **Writing pipelines** | [Tasks & Execution Lifecycle](tasks/defining-tasks.md) → [CLI and Groups](tasks/cli-and-groups.md) → [Inputs](tasks/inputs.md) → [Task Types](#iii-task-types) |
| **Running zrb for a team** (config, web UI, CI) | [Environment Variables](configuration/env-vars.md) → [Web UI Guide](operations/web-ui.md) → [CI/CD Integration](operations/ci-cd.md) |
| **Contributing to zrb** | [Contributing](contributing/README.md) → [Architecture](architecture/README.md) → [ADRs](adr/README.md) |

Prefer copy-pasting a working example? See [`examples/`](../examples/README.md).

For maintainers, three maps have three jobs: the [Code Map](contributing/code-map.md) is where code lives, the [Change Map](architecture/change-map.md) is symptom → file, and the [Quick Map](contributing/_merge-quick-map.md) is the LLM layers.

---

## I. The Agent

See the [LLM docs index](agent/README.md) for every page about `zrb llm chat`, `LLMTask` and `LLMChatTask`, grouped into using, configuring, and programming the agent. Writing a plugin in its own repository? Import from [`zrb.plugin`](agent/plugins.md), the versioned surface that survives zrb refactors.

## II. Core Concepts

- [Tasks & Execution Lifecycle](tasks/defining-tasks.md) — `zrb_init.py`, the three ways to define a task, dependencies, and flow control
- [CLI and Groups](tasks/cli-and-groups.md)
- [Inputs](tasks/inputs.md)
- [Environments (Envs)](tasks/environments.md)
- [Session, Context & XCom](tasks/context-and-xcom.md)
- [The `@make_task` Decorator](tasks/_merge-make-task.md) — full parameter reference
- [XCom Deep Dive](tasks/_merge-xcom-deep-dive.md) — queue methods, patterns and pitfalls

## III. Task Types

- [Task & CmdTask](tasks/python-and-shell-tasks.md) — Python actions and shell commands
- [Custom Tasks](tasks/custom-tasks.md) — subclassing `BaseTask`
- [Readiness: HttpCheck & TcpCheck](tasks/readiness-checks.md)
- [Automation: Triggers & Schedulers](tasks/triggers-and-schedulers.md)
- [File Ops: Scaffolder & RsyncTask](tasks/file-operations.md)
- [LLMChatTask API Reference](agent/llmchat-task-reference.md)
- [LLMTask API Reference](agent/llm-task-reference.md) — single-shot LLM step for pipelines
- [Built-in Helper Tasks](tasks/builtin-tasks.md) — Git, Base64, UUID, HTTP, remote hosts, and more

## IV. Configuration

- [Environment Variables](configuration/env-vars.md) — general, task-runtime, CLI colour, and web UI settings
- [LLM Configuration](configuration/llm-config.md) — index of every `ZRB_LLM_*` setting, one page per feature: [models & rate limits](configuration/llm-models.md) · [prompts](configuration/llm-prompts.md) · [conversation context](configuration/llm-context.md) · [tools & extensions](configuration/llm-tools.md) · [chat TUI](configuration/llm-tui.md) · [timeouts & limits](configuration/llm-limits.md) · [voice & camera](configuration/llm-voice-camera.md)
- [LLM Component Collections](agent/component-registries.md) — registries for skills, agents, hooks, prompts and tools

## V. Advanced Topics

- [Web UI Guide](operations/web-ui.md)
- [White-labeling: Create a Custom CLI](operations/white-labeling.md)
- [CI/CD Integration](operations/ci-cd.md)
- [Logging](operations/logging.md)
- [Testing Zrb Tasks](tasks/testing-tasks.md)
- [Upgrading Guide](operations/upgrading.md) (4.x; pre-4.0 releases in [Upgrading History](operations/upgrading-history.md))

## VI. For Contributors

- [Contributing](contributing/README.md) — where to start, in the order you will need it
- [Architecture: The Design of Zrb](architecture/README.md) — each part's problem, principles and invariants
- [Architecture Decision Records](adr/README.md) — why things are the way they are
- [LLM Chat Request Lifecycle](architecture/chat-request-tour.md) — one request traced through the source
- Technical specs: [Context Propagation](technical-specs/context-propagation.md), [LLM Memory](technical-specs/llm-memory.md), [LLM Notes Directory](technical-specs/llm-context.md), [LLM History Sanitization](technical-specs/llm-history-sanitization.md)

## VII. Changelog

- [Changelog](changelog/README.md) — full release history

---

🔖 [Zrb README](../README.md) > Documentation Home
