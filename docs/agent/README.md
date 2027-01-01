🔖 [Documentation Home](../README.md) > Agent

# The Agent: `zrb llm chat` and the LLM Tasks

Everything about zrb's coding agent: using it in the terminal, programming it from Python, extending it, and keeping it safe. New here? Do [Your First Chat](../get-started/first-chat.md) first, then [Chat](chat.md).

## Table of Contents

- [Which extension point do I need?](#which-extension-point-do-i-need)
- [Use the chat](#use-the-chat)
- [Program the agent in Python](#program-the-agent-in-python)
- [Extend it](#extend-it)
- [Control and safety](#control-and-safety)
- [Reference](#reference)
- [Under the hood](#under-the-hood)
- [Related](#related)

## Which extension point do I need?

| You want to… | Mechanism | Read |
| --- | --- | --- |
| Let the agent **do** something only your code can (call an API, query a database) | A tool | [Tools](tools.md) |
| Teach it a **method** for a kind of job, loaded on demand | A skill (`SKILL.md`) | [Skills](skills.md) |
| Hand a separable job to a **worker with its own context** and tool list | A sub-agent (`AGENT.md`) | [Sub-agents](sub-agents.md) |
| Run code **when something happens** (before a tool call, at session start), or block and rewrite a call | A hook | [Hooks](hooks.md) |
| Use tools from an **existing server** | MCP | [MCP Support](mcp.md) |
| Give it **code intelligence** (definitions, references, diagnostics) | LSP | [LSP Support](lsp.md) |
| Change **who it is** or add standing rules | Persona file, `append_prompt`, `PromptManager` | [Programming the Prompt](prompts.md), [Recipes](recipes.md) |
| Use a **different model**, a gateway, or route by task | Model settings, `model_getter` | [Models](models.md) |
| Control **how long chats** stay affordable, and what it remembers | Compaction, memory, history processors | [Context and Memory](context-and-memory.md) |
| Decide **which tool calls** run, ask or are denied | Permission policy | [Permission Policy](permissions.md) |
| Confine its **files and shell** | Sandbox | [Sandbox](sandbox.md) |
| Approve calls in **Slack, Telegram, a web page** or your own UI | Approval channel, custom UI | [Customizing Tool Approval](approval.md), [Custom UI](custom-ui.md) |
| Add a **slash command** or an outside trigger | Custom command, trigger | [LLMChatTask API Reference](llmchat-task-reference.md#triggers--custom-commands) |
| Put the agent **inside a pipeline** | `LLMTask` | [Programming the Agent](llm-tasks.md) |
| Change the **defaults of every chat** in a project | A registry in `zrb_init.py`, or a `ZRB_LLM_*` variable | [LLM Component Registries](component-registries.md) |
| Ship an extension from **its own repository** | The plugin API | [The Plugin API](plugins.md) |
| Talk to it, or have it talk, by **voice** | Dictation and speech | [Voice and Camera](voice-and-camera.md), [Programming the Voice](programming-the-voice.md) |
| Reuse a **Claude Code** setup | Compatible files | [Claude Code Compatibility](claude-compatibility.md) |

Not sure where a change belongs across the whole of zrb, tasks included? Start at [Extending zrb](../extending-zrb.md).

## Use the chat

| Page | Read it to… |
| --- | --- |
| [Chat](chat.md) | Drive `zrb llm chat`: flags, slash commands, modes, attachments, queued messages |
| [Models](models.md) | Pick a model, point zrb at a gateway, route models per task |
| [Context and Memory](context-and-memory.md) | Understand compaction, long-term memory, sessions and `/rewind` |
| [Session Messaging](session-messaging.md) | Let two chats on one machine hand work to each other |
| [Voice and Camera](voice-and-camera.md) | Use `/photo`, dictation and replies read aloud |
| [Voice & Photo Troubleshooting](voice-troubleshooting.md) | Fix microphone, speaker and camera setup per platform |
| [Choosing Between Agent Harnesses](harness-comparison.md) | Decide when zrb is the right tool, against Claude Code, opencode and others |

## Program the agent in Python

| Page | Read it to… |
| --- | --- |
| [Programming the Agent](llm-tasks.md) | See every way to shape the agent from Python, and use it as a pipeline node |
| [Programming the Prompt](prompts.md) | Go from a plain `message` string to a composed `PromptManager` |
| [Recipes](recipes.md) | Copy a tested snippet: a gateway, a tool, the persona, a skill, a sub-agent |
| [LLM Component Registries](component-registries.md) | Change the defaults of every chat from `zrb_init.py` or the environment |
| [Programming the Voice](programming-the-voice.md) | Script voice input and output, or plug in your own speech backend |

## Extend it

| Page | Read it to… |
| --- | --- |
| [Tools](tools.md) | Know the built-in tools and add your own |
| [Skills](skills.md) | Write a skill: a method the agent loads when needed |
| [Sub-agents](sub-agents.md) | Write a sub-agent and control delegation |
| [Hooks](hooks.md) | Run commands, prompts or agents at lifecycle events |
| [Built-in Hooks](built-in-hooks.md) | See the hooks zrb registers itself (memory, finish nudge) and switch them off |
| [MCP Support](mcp.md) | Connect Model Context Protocol servers |
| [LSP Support](lsp.md) | Give the agent language-server code intelligence |
| [Custom UI and Approval Channels](custom-ui.md) | Put the agent behind Telegram, Discord, HTTP or your own UI |
| [The Plugin API](plugins.md) | Write a plugin in its own repository against `zrb.plugin` |
| [Claude Code Compatibility](claude-compatibility.md) | See what from a Claude Code setup loads, and where zrb differs |

## Control and safety

| Page | Read it to… |
| --- | --- |
| [Permission Policy](permissions.md) | Decide which tool calls run, ask or are denied, and use Plan Mode |
| [Customizing Tool Approval](approval.md) | Change what the approval prompt shows, auto-approve or deny calls in code |
| [Sandbox](sandbox.md) | Confine the agent's file access and shell commands |

## Reference

| Page | Read it to… |
| --- | --- |
| [LLMChatTask API Reference](llmchat-task-reference.md) | Look up `LLMChatTask`'s constructor and builder methods |
| [LLMTask API Reference](llm-task-reference.md) | Look up `LLMTask`'s parameters and overridable methods |
| [LLM Configuration](../configuration/llm-config.md) | Look up any `ZRB_LLM_*` setting |

## Under the hood

| Page | Read it to… |
| --- | --- |
| [LLM Chat Request Lifecycle](../architecture/chat-request-tour.md) | Follow one `zrb llm chat` request through the source |
| [Architecture](../architecture/README.md) | Understand the design of each LLM subsystem |
| [LLM Memory](../technical-specs/llm-memory.md) | See what the memory store keeps, and when it reaches the prompt |

## Related

- [Extending zrb](../extending-zrb.md): the hub for every extension point, tasks included
- [Tasks](../tasks/README.md): the pipeline engine the agent runs inside
- [Configuration](../configuration/llm-config.md): every LLM setting, once
- [Operations](../operations/README.md): the web UI, CI/CD and logging for a running agent
- [Architecture](../architecture/README.md): why the agent is built the way it is
- [Contributing](../contributing/README.md): change the agent's own code

---

🔖 [Documentation Home](../README.md) > Agent
