🔖 [Documentation Home](../docs/README.md) > Examples

# Examples

Each folder is a self-contained `zrb_init.py` you can copy into your own project and adapt. Find the one closest to what you are building, run it, then read the guide it links to.

## Run an example

```bash
cd examples/basic-task
zrb            # lists the tasks this example registers
zrb hello      # runs one of them
```

zrb reads the `zrb_init.py` in the directory you run it from, so `cd` into an example first. New to zrb? Do [Your First Pipeline](../docs/get-started/first-pipeline.md), then start with the Basics table.

## Basics

| Example | What it shows | Guide |
| --- | --- | --- |
| [`basic-task`](basic-task/README.md) | `Task` with inputs and a plain Python action, `Tpl`, `@make_task` | [Defining Tasks](../docs/tasks/defining-tasks.md) |
| [`cmd-task`](cmd-task/README.md) | Running shell commands with `CmdTask` | [Python and Shell Tasks](../docs/tasks/python-and-shell-tasks.md) |
| [`async-task`](async-task/README.md) | Writing an async task with `asyncio` | [Python and Shell Tasks](../docs/tasks/python-and-shell-tasks.md) |
| [`task-dependencies`](task-dependencies/README.md) | Chaining tasks with `>>` and `<<`, fallbacks and successors | [Dependencies and Flow](../docs/tasks/dependencies-and-flow.md) |
| [`task-groups`](task-groups/README.md) | Organizing tasks into subcommands with `Group` | [CLI and Groups](../docs/tasks/cli-and-groups.md) |

## Automation and serving

| Example | What it shows | Guide |
| --- | --- | --- |
| [`trigger-scheduler`](trigger-scheduler/README.md) | Event-driven and scheduled (cron) tasks | [Triggers and Schedulers](../docs/tasks/triggers-and-schedulers.md) |
| [`web-auth`](web-auth/README.md) | Authentication for the web UI | [Web UI](../docs/operations/web-ui.md#how-do-i-turn-on-login) |

## Programming the LLM agent

| Example | What it shows | Guide |
| --- | --- | --- |
| [`agent-in-pipeline`](agent-in-pipeline/README.md) | An `LLMTask` as an ordinary DAG node, with a custom in-process tool | [Programming the Agent](../docs/agent/llm-tasks.md) |
| [`llm-hooks`](llm-hooks/README.md) | Lifecycle hooks (`PRE_TOOL_USE`, and others) for an `LLMChatTask` | [Hooks](../docs/agent/hooks.md) |
| [`permission-policy`](permission-policy/README.md) | A custom `PermissionPolicy` that gates tool use | [Permission Policy](../docs/agent/permissions.md) |
| [`plan-mode`](plan-mode/README.md) | Plan Mode's read-only discovery phase | [Permission Policy → Plan Mode](../docs/agent/permissions.md#plan-mode) |
| [`model-tiering`](model-tiering/README.md) | Automatic model downgrading with `model_getter` and `model_renderer` | [Models](../docs/agent/models.md) |
| [`live-context`](live-context/README.md) | Injecting live, per-turn runtime state into the prompt | [Programming the Prompt](../docs/agent/prompts.md) |
| [`lsp-config`](lsp-config/README.md) | Registering a custom Language Server for code intelligence | [LSP Support](../docs/agent/lsp.md) |
| [`chat-gpio-ptt`](chat-gpio-ptt/README.md) | Driving a chat session from hardware buttons with `append_trigger` | [LLMChatTask Reference](../docs/agent/llmchat-task-reference.md) |
| [`voice-interaction`](voice-interaction/README.md) | Spoken replies and voice input with `enable_speech` and `enable_dictation` | [Voice and Camera](../docs/agent/voice-and-camera.md) |

## Custom chat UIs

| Example | What it shows | Guide |
| --- | --- | --- |
| [`chat-minimal-ui`](chat-minimal-ui/README.md) | The simplest custom UI backend: implement two methods | [Custom UI](../docs/agent/custom-ui.md) |
| [`chat-sse`](chat-sse/README.md) | Server-Sent Events and CLI dual mode | [Custom UI](../docs/agent/custom-ui.md) |
| [`chat-telegram`](chat-telegram/README.md) | CLI and Telegram dual mode | [Custom UI](../docs/agent/custom-ui.md) |

## Appearance

| Example | What it shows | Guide |
| --- | --- | --- |
| [`themes`](themes/README.md) | Shell scripts for curated `zrb llm chat` colour palettes | [Chat TUI Configuration](../docs/configuration/llm-tui.md) |
| [`themes/monokai`](themes/monokai/README.md) | A custom theme registered with `register_theme` | [Chat TUI Configuration](../docs/configuration/llm-tui.md) |

## Related

- [Extending zrb](../docs/extending-zrb.md) — what you want to change, the extension point that does it, and the example for it
- [Tasks](../docs/tasks/README.md) — the guides behind the Basics and Automation examples
- [The Agent](../docs/agent/README.md) — the guides behind the LLM and chat UI examples
- [LLM Recipes](../docs/agent/recipes.md) — tested snippets for the most common agent changes

---

🔖 [Documentation Home](../docs/README.md) > Examples
