🔖 [Zrb README](../README.md) > Documentation Home

# Zrb Documentation

Zrb is a Python automation tool with an AI agent built in. You define tasks in plain Python, chain them into pipelines, and run them from the shell or a web page. The same engine runs `zrb llm chat`, a coding agent you can program and extend.

This page lists every page once, under the section that owns it.

## Start here

| You want to… | Read, in order |
| --- | --- |
| Try zrb for the first time | [Installation](get-started/installation.md) → [Your first pipeline](get-started/first-pipeline.md) → [Your first chat](get-started/first-chat.md) |
| Automate work with tasks | [Tasks](tasks/README.md) → [Defining tasks](tasks/defining-tasks.md) → [Dependencies and flow](tasks/dependencies-and-flow.md) |
| Use the AI agent | [Your first chat](get-started/first-chat.md) → [The chat](agent/chat.md) → [Recipes](agent/recipes.md) |
| Make zrb do something it does not do yet | [Extending zrb](extending-zrb.md) |
| Run zrb for a team (web UI, CI, your own CLI) | [Operations](operations/README.md) |
| Look up a setting | [Configuration](configuration/env-vars.md) and the [LLM configuration index](configuration/llm-config.md) |
| Change zrb itself | [Contributing](contributing/README.md) → [Architecture](architecture/README.md) |

Prefer a working example to copy? See [`examples/`](../examples/README.md).

## The map

The docs have seven sections. Each answers a different question, so a topic lives in exactly one of them:

| Section | Answers | Kind of page |
| --- | --- | --- |
| [Get started](#get-started) | How do I install zrb and get a first result? | Tutorials |
| [Tasks](#tasks) | How do I automate work with tasks and pipelines? | Guides |
| [Agent](#agent) | How do I use, program and extend the AI agent? | Guides and API reference |
| [Operations](#operations) | How do I run zrb for a team? | Guides |
| [Configuration](#configuration) | What does this setting do? | Reference |
| [Architecture and decisions](#architecture-and-decisions) | Why is zrb built this way? | Explanation |
| [Contributing](#contributing) | How do I change zrb and get it merged? | Process |

[Extending zrb](extending-zrb.md) cuts across the sections: it maps what you want to change to the extension point and the page that covers it.

## Get started

- [Installation](get-started/installation.md) — install zrb on macOS, Linux, Windows, Termux or Docker, and check it works
- [Your first pipeline](get-started/first-pipeline.md) — write two tasks, connect them, run them from the shell and the web UI
- [Your first chat](get-started/first-chat.md) — connect a model and hold a first conversation with the agent

## Tasks

Start at the [Tasks section index](tasks/README.md).

- **Concepts:** [Defining tasks](tasks/defining-tasks.md) · [Dependencies and flow](tasks/dependencies-and-flow.md) · [CLI and groups](tasks/cli-and-groups.md) · [Inputs](tasks/inputs.md) · [Environments](tasks/environments.md) · [Context and XCom](tasks/context-and-xcom.md)
- **Task types:** [Python and shell tasks](tasks/python-and-shell-tasks.md) · [Custom tasks](tasks/custom-tasks.md) · [Readiness checks](tasks/readiness-checks.md) · [Triggers and schedulers](tasks/triggers-and-schedulers.md) · [File operations](tasks/file-operations.md) · [Built-in tasks](tasks/builtin-tasks.md)
- **Quality:** [Testing tasks](tasks/testing-tasks.md)

## Agent

Start at the [Agent section index](agent/README.md).

- **Use the chat:** [The chat](agent/chat.md) · [Recipes](agent/recipes.md) · [Voice and camera](agent/voice-and-camera.md) · [Voice troubleshooting](agent/voice-troubleshooting.md) · [Session messaging](agent/session-messaging.md) · [Choosing a harness](agent/harness-comparison.md)
- **Program it in Python:** [LLM tasks](agent/llm-tasks.md) · [Prompts](agent/prompts.md) · [Models](agent/models.md) · [Context and memory](agent/context-and-memory.md) · [Component registries](agent/component-registries.md)
- **Extend it:** [Tools](agent/tools.md) · [Skills](agent/skills.md) · [Sub-agents](agent/sub-agents.md) · [Hooks](agent/hooks.md) · [Built-in hooks](agent/built-in-hooks.md) · [MCP](agent/mcp.md) · [LSP](agent/lsp.md) · [Custom UI](agent/custom-ui.md) · [Programming the voice](agent/programming-the-voice.md) · [Plugins](agent/plugins.md) · [Claude Code compatibility](agent/claude-compatibility.md)
- **Control and safety:** [Permissions](agent/permissions.md) · [Approval](agent/approval.md) · [Sandbox](agent/sandbox.md)
- **Reference:** [LLMTask](agent/llm-task-reference.md) · [LLMChatTask](agent/llmchat-task-reference.md)

## Operations

Start at the [Operations section index](operations/README.md).

- [Web UI](operations/web-ui.md) · [CI/CD](operations/ci-cd.md) · [White-labeling](operations/white-labeling.md) · [Logging](operations/logging.md) · [Upgrading](operations/upgrading.md) · [Upgrading history (1.x–3.x)](operations/upgrading-history.md)

## Configuration

Every setting is an environment variable, documented on exactly one page.

- [Environment variables](configuration/env-vars.md) — general, task runtime, CLI colors and web UI
- [LLM configuration index](configuration/llm-config.md) — every `ZRB_LLM_*` setting, by feature: [models](configuration/llm-models.md) · [prompts](configuration/llm-prompts.md) · [context](configuration/llm-context.md) · [tools](configuration/llm-tools.md) · [chat TUI](configuration/llm-tui.md) · [limits](configuration/llm-limits.md) · [voice and camera](configuration/llm-voice-camera.md)

## Architecture and decisions

- [Architecture](architecture/README.md) — the context zrb works in, the parts, and how each part is designed; four tiers from the whole system down to single features
- [Chat request tour](architecture/chat-request-tour.md) — one `zrb llm chat` message followed through the source
- [Change map](architecture/change-map.md) — from a symptom or an intent to the file that decides it
- [Technical specs](technical-specs/README.md) — exact internals: [context propagation](technical-specs/context-propagation.md), [memory](technical-specs/llm-memory.md), [notes directory](technical-specs/llm-context.md), [history sanitization](technical-specs/llm-history-sanitization.md)
- [Architecture Decision Records](adr/README.md) — one record per decision, with the alternatives rejected

## Contributing

Start at [Contributing](contributing/README.md).

- **Process:** [Maintainer guide](contributing/maintainer-guide.md) · [Agent workflow](contributing/agent-workflow.md) · [Releasing](contributing/releasing.md)
- **Rules:** [Coding conventions](contributing/coding-conventions.md) · [Framework conventions](contributing/framework-conventions.md) · [Which pattern do I reach for?](contributing/which-pattern.md) · [Writing docs](contributing/writing-docs.md)
- **Maps:** [Code map](contributing/code-map.md) (by directory) · [Feature index](contributing/feature-index.md) (by feature) · [Change map](architecture/change-map.md) (by symptom) · [Glossary](contributing/glossary.md)
- **Measuring:** [Performance](contributing/performance.md) · [Evaluating the agent](contributing/evaluating-the-agent.md)

## Changelog

- [Changelog](changelog/README.md) — every release

---

🔖 [Zrb README](../README.md) > Documentation Home
