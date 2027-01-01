🔖 [Documentation Home](README.md) > Extending Zrb

# Extending Zrb

Almost everything in zrb can be changed without forking it. This page tells you which extension point fits what you want, then sends you to the guide and a working example.

## Table of Contents

- [Where your extension code lives](#where-your-extension-code-lives)
- [Automate work: tasks and pipelines](#automate-work-tasks-and-pipelines)
- [Shape the agent](#shape-the-agent)
- [Control what the agent may do](#control-what-the-agent-may-do)
- [Give the agent a new front end](#give-the-agent-a-new-front-end)
- [Change settings without code](#change-settings-without-code)
- [Share an extension with others](#share-an-extension-with-others)
- [Change zrb itself](#change-zrb-itself)
- [Related](#related)

## Where your extension code lives

Extensions are plain Python. zrb finds them in three places, loaded at startup in this order:

1. **`ZRB_INIT_MODULES`**: importable packages, usually a plugin you installed with `pip`. See [Plugins](agent/plugins.md).
2. **`ZRB_INIT_SCRIPTS`**: absolute paths to Python files, for code that is not a package.
3. **`zrb_init.py`**: found by walking up from the current directory, so a project, its parent and your home directory can each add their own. See [Defining tasks](tasks/defining-tasks.md).

Each of these runs once, before any task runs. Anything it registers (a task, a tool, a hook, a UI) is then available to every command.

## Automate work: tasks and pipelines

| I want to… | Use | Guide | Example |
| --- | --- | --- | --- |
| Run a shell command or a Python function by name | `CmdTask`, `Task`, `@make_task` | [Python and shell tasks](tasks/python-and-shell-tasks.md), [Defining tasks](tasks/defining-tasks.md) | [`basic-task`](../examples/basic-task), [`cmd-task`](../examples/cmd-task) |
| Run steps in order, retry them, or skip them on a condition | `>>`, `retries`, `execute_condition`, `fallback` | [Dependencies and flow](tasks/dependencies-and-flow.md) | [`task-dependencies`](../examples/task-dependencies) |
| Ask the user for values, or read environment variables | `Input` types, `Env`, `EnvFile` | [Inputs](tasks/inputs.md), [Environments](tasks/environments.md) | [`basic-task`](../examples/basic-task) |
| Pass data from one task to the next | XCom | [Context and XCom](tasks/context-and-xcom.md) | [`task-dependencies`](../examples/task-dependencies) |
| Organize commands as `zrb <group> <task>` | `Group` | [CLI and groups](tasks/cli-and-groups.md) | [`task-groups`](../examples/task-groups) |
| Write a reusable kind of task | Subclass `BaseTask` | [Custom tasks](tasks/custom-tasks.md) | [`async-task`](../examples/async-task) |
| Wait until a server or port is ready | `HttpCheck`, `TcpCheck` | [Readiness checks](tasks/readiness-checks.md) | |
| React to an event or run on a schedule | `BaseTrigger`, `Scheduler` | [Triggers and schedulers](tasks/triggers-and-schedulers.md) | [`trigger-scheduler`](../examples/trigger-scheduler) |
| Generate files from a template, or sync files to a host | `Scaffolder`, `RsyncTask` | [File operations](tasks/file-operations.md) | |
| Put an LLM step inside a pipeline | `LLMTask` | [LLM tasks](agent/llm-tasks.md) | [`agent-in-pipeline`](../examples/agent-in-pipeline) |
| Test my tasks | pytest and the task API | [Testing tasks](tasks/testing-tasks.md) | |

## Shape the agent

The agent is an `LLMChatTask` (the `zrb llm chat` command) or an `LLMTask` (a single step). Each part below can be added to zrb's default agent from `zrb_init.py`, or set on your own task.

| I want the agent to… | Use | Guide | Example |
| --- | --- | --- | --- |
| Do something new (call an API, query a database) | A tool: a plain Python function | [Tools](agent/tools.md), [Recipes → Add a tool](agent/recipes.md#add-a-tool-to-zrb-llm-chat) | [`agent-in-pipeline`](../examples/agent-in-pipeline) |
| Follow a procedure only when it is relevant | A skill (`SKILL.md`) | [Skills](agent/skills.md) | |
| Hand a focused job to a specialist | A sub-agent (`AGENT.md`) | [Sub-agents](agent/sub-agents.md) | |
| Act with a different persona or extra rules | Prompt sections | [Prompts](agent/prompts.md) | |
| See live state (time, branch, a sensor) every turn | Live context | [Prompts](agent/prompts.md) | [`live-context`](../examples/live-context) |
| Use another model, provider or gateway, or switch model by task | Model settings, model getter | [Models](agent/models.md) | [`model-tiering`](../examples/model-tiering) |
| Remember facts across sessions, or keep long chats in budget | Memory, compaction | [Context and memory](agent/context-and-memory.md) | |
| Run my code before or after a tool call, a prompt or a turn | A hook | [Hooks](agent/hooks.md) | [`llm-hooks`](../examples/llm-hooks) |
| Use tools from an external server | MCP | [MCP](agent/mcp.md) | |
| Understand code by symbol (definitions, references, renames) | LSP | [LSP](agent/lsp.md) | [`lsp-config`](../examples/lsp-config) |
| Replace a default component everywhere (a tool set, a skill list) | Registries and managers | [Component registries](agent/component-registries.md) | |

## Control what the agent may do

| I want to… | Use | Guide | Example |
| --- | --- | --- | --- |
| Allow, ask or deny a tool, or a tool with certain arguments | A permission policy | [Permissions](agent/permissions.md) | [`permission-policy`](../examples/permission-policy) |
| Let the agent explore read-only before it changes anything | Plan mode | [Permissions](agent/permissions.md) | [`plan-mode`](../examples/plan-mode) |
| Change how a person is asked to approve, or who is asked | Approval policies, response handlers, approval channels | [Approval](agent/approval.md) | |
| Keep file and shell access inside the project | The sandbox | [Sandbox](agent/sandbox.md) | |

## Give the agent a new front end

| I want to… | Use | Guide | Example |
| --- | --- | --- | --- |
| Chat through Telegram, Slack, a web socket or my own app | A custom UI (`SimpleUI`, `EventDrivenUI`, `BaseUI`) | [Custom UI](agent/custom-ui.md) | [`chat-minimal-ui`](../examples/chat-minimal-ui), [`chat-telegram`](../examples/chat-telegram), [`chat-sse`](../examples/chat-sse) |
| Talk to the agent and hear it reply | Dictation and speech | [Voice and camera](agent/voice-and-camera.md) | [`voice-interaction`](../examples/voice-interaction) |
| Plug in another speech-to-text or text-to-speech service | Voice backends | [Programming the voice](agent/programming-the-voice.md) | |
| Start a chat turn from a button, a sensor or a timer | `append_trigger` | [LLMChatTask reference](agent/llmchat-task-reference.md) | [`chat-gpio-ptt`](../examples/chat-gpio-ptt) |
| Ship zrb under my own command name | White-labeling | [White-labeling](operations/white-labeling.md) | |
| Change the colors of the chat and the CLI | Themes (`ZRB_THEME`, `register_theme`) | [Chat TUI settings](configuration/llm-tui.md) | [`themes`](../examples/themes) |

## Change settings without code

Every setting is an environment variable, documented once in [Configuration](configuration/env-vars.md) and the [LLM configuration index](configuration/llm-config.md). A component can be configured through three channels, which stack as layers rather than compete:

- **An environment variable** names things: which model, which tools, which skills directories.
- **`zrb_init.py`** builds and replaces things: a new tool, a replaced prompt section.
- **A task argument** replaces the value for one task only.

[Component registries → Three configuration channels](agent/component-registries.md#three-configuration-channels) explains how the layers resolve.

## Share an extension with others

Package your tools, hooks, skills and tasks as a normal Python package that imports only from `zrb.plugin`. That module is versioned, so your plugin keeps working when zrb's internals move. Users install it with `pip` and list it in `ZRB_INIT_MODULES`. See [Plugins](agent/plugins.md).

## Change zrb itself

When an extension point is not enough, read [Contributing](contributing/README.md), then [Architecture](architecture/README.md) for how the parts fit, and [Which pattern do I reach for?](contributing/which-pattern.md) for where new code belongs.

## Related

- [Documentation Home](README.md) — every page, by section
- [Agent](agent/README.md) — the agent section index, with its own extension-point table
- [Tasks](tasks/README.md) — the tasks section index
- [Examples](../examples/README.md) — every runnable example, with the page that explains it

---

🔖 [Documentation Home](README.md) > Extending Zrb
