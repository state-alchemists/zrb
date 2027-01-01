🔖 [Documentation Home](../README.md) > [Agent](README.md) > Programming the Agent

# Programming the Agent

`zrb llm chat` works out of the box. Everything it does is also a value you can supply or a Python callable you can register, **in the same file where you define the rest of your automation**. This page is the map: the two task types (`LLMTask` and `LLMChatTask`), the hooks that shape them, history processors, and the agent as a step in a pipeline.

## Table of Contents

- [When do I need Python at all?](#when-do-i-need-python-at-all)
- [Which task type do I use?](#which-task-type-do-i-use)
- [What can I change, and where is it documented?](#what-can-i-change-and-where-is-it-documented)
- [How do I change the prompt?](#how-do-i-change-the-prompt)
- [How do I rewrite or prune the history?](#history-processors)
- [How do I use the agent as a pipeline step?](#the-agent-as-a-pipeline-node)
- [Related](#related)

## When do I need Python at all?

For "chat with my codebase" you never touch any of it. Reach for Python when behavior must depend on **runtime state**, integrate **in-process with your own code**, or live **inside a larger program**:

- The agent needs an ability only your code provides (query your database, hit an internal API): a **custom tool**.
- A model decision should depend on the task (cost, sensitivity, length): a **model callable**.
- Approvals must flow through your own channel (Slack, a web UI, company auth): an **approval channel**.
- The system prompt must carry live facts (current sprint, deploy target, schema): a **dynamic prompt section**.
- Long conversations must stay affordable, or secrets must be redacted: a **history processor**.
- The agent is one step between deterministic tasks: the **agent as a pipeline node**.

To change the built-in `zrb llm chat` instead of building a new task, see [Recipes](recipes.md) and [LLM Component Registries](component-registries.md).

## Which task type do I use?

| | `LLMTask` | `LLMChatTask` |
| --- | --- | --- |
| **Use it for** | A pipeline step: one message in, one answer out | Your own interactive chat |
| **Turns per run** | One. History persists across runs under a fixed `conversation_name` | A multi-turn conversation in a full-screen TUI |
| **Starts with** | No tools, no system-prompt sections | Same: no tools, no sections |
| **Extras** | Tools, hooks, history processors, permissions, sandbox | All of those, plus custom commands, triggers, response handlers, tool policies, UIs |

Both accept `message`, `system_prompt` and `prompt_manager` as values, templates, callables or sections ([Programming the Prompt](prompts.md)). The full parameter and method lists are in the [LLMTask API Reference](llm-task-reference.md) and the [LLMChatTask API Reference](llmchat-task-reference.md), which also holds the [side-by-side comparison](llmchat-task-reference.md#comparison-with-llmtask).

### `LLMTask`: single shot

```python
from zrb import LLMTask, StrInput, Tpl, cli

summarize_task = cli.add_task(
    LLMTask(
        name="summarize",
        system_prompt="You are an expert summarizer.",
        input=StrInput(name="text"),
        message=Tpl("Please summarize the following text: {ctx.input.text}")
    )
)
```

### `LLMChatTask`: conversational

```python
from zrb import LLMChatTask, Tpl, cli, StrInput
from zrb.llm.presentation.ui import UIConfig

custom_chat = cli.add_task(
    LLMChatTask(
        name="custom-chat",
        ui_config=UIConfig(greeting="Hello from your custom assistant!"),
        input=[StrInput(name="user_message", description="Your message")],
        message=Tpl("{ctx.input.user_message}")
    )
)
```

A task you construct starts **bare**. To give it zrb's tools see [Tools → Equipping a custom host](tools.md#equipping-a-custom-host-with-the-shipped-tool-surface), or copy the tested [own chat task recipe](recipes.md#build-your-own-chat-task-with-zrbs-tools).

## What can I change, and where is it documented?

| Capability | How | Guide |
| --- | --- | --- |
| Custom tools | `tools=[fn]` or `task.append_tool(fn)`: a plain Python function, in-process | [Tools](tools.md) |
| Skills | Files, or `skill_registry`; `active_skills=[...]` to pre-activate | [Skills](skills.md) |
| Sub-agents | Files, or `sub_agent_registry` | [Sub-agents](sub-agents.md) |
| Lifecycle hooks | `task.append_hook_factory(...)`: fire on tool calls, prompts, session start and end | [Hooks](hooks.md) |
| Permission policy | `permissions=PermissionPolicy(...)`: allow, ask or deny per tool | [Permission Policy](permissions.md) |
| Filesystem sandbox | `sandbox=SandboxPolicy(...)` (or `True`/`False`) | [Sandbox](sandbox.md) |
| Approval channel | `approval_channel=...` or `chat_task.append_approval_channel(...)`: async approval over any transport | [Customizing Tool Approval](approval.md), [Custom UI](custom-ui.md) |
| Model choice and routing | `model=lambda ctx: ...`, `model_getter` and `model_renderer` | [Models](models.md) |
| Prompt: string, template, callable, sections | `message=`, `system_prompt=`, `prompt_manager=` | [Programming the Prompt](prompts.md) |
| Compaction and history | `history_processors=[fn]`; the summarizer | [below](#history-processors), [Context and Memory](context-and-memory.md) |
| Custom UI | `ui=...` or `ui_factory=...`: TUI, web/SSE, chat bot | [Custom UI](custom-ui.md) |
| Voice | `enable_dictation(...)` and `enable_speech(...)`: input, spoken events, TTS backends | [Programming the Voice](programming-the-voice.md) |
| Everything in one registry, project-wide | `*_registry` in `zrb_init.py` | [LLM Component Registries](component-registries.md) |

A custom tool is a typed function. Its signature and docstring are the spec the model sees:

```python
from zrb import LLMChatTask

async def get_open_incidents(team: str) -> str:
    """Return the current open incidents for a given team."""
    return my_oncall_db.query(team)  # your code, in-process

chat = LLMChatTask(name="ops-chat", tools=[get_open_incidents])
```

## How do I change the prompt?

Everything the model reads, the per-turn `message` and the standing `system_prompt`, is a value you supply: a string, a `{ctx...}` template, a callable, or a composed `PromptManager` with reorderable sections and live-state providers. The whole ladder has its own page: [Programming the Prompt](prompts.md). The two most common runtime needs:

```python
# The whole system prompt as a callable, evaluated per execution
LLMTask(
    name="deploy-helper",
    system_prompt=lambda ctx: f"You are deploying to {ctx.env.DEPLOY_TARGET}. Be careful in prod.",
)

# A named live-context line, appended to every user turn
pm.add_live_context("sprint", lambda ctx: f"Active sprint: {load_current_sprint()}")
```

## History processors

A history processor is an async callable that receives the conversation history and returns a (possibly modified) one. It runs once per run, before the request is sent (and is skipped when a `PreCompact` hook blocks compaction). Use one to keep the context affordable, strip sensitive data, or inject retrieved context.

- **Signature.** `processor(messages, reserved_tokens)`, where `reserved_tokens` is the system prompt's token count. Accept the second argument even if you ignore it.
- **Order.** Several processors run in sequence, in registration order.
- **Errors.** Processors are not wrapped: an exception fails the run, so catch what you can recover from. (The built-in summarizer leaves the history unchanged if summarization fails.)

```python
HistoryProcessor = Callable[..., Awaitable[list[ModelMessage]]]

async def redact_secrets(messages, reserved_tokens=0):
    for m in messages:
        ...  # scrub tokens and keys from message parts
    return messages

LLMTask(name="safe-agent", history_processors=[redact_secrets])
# or, after construction:  task.append_history_processor(redact_secrets)
```

For automatic summarization past a token threshold, zrb ships a factory so you do not write the windowing logic yourself:

```python
from zrb.llm.engine.summarizer.history_summarizer import create_summarizer_history_processor

summarizer = create_summarizer_history_processor(
    conversational_token_threshold=40_000,  # summarize older turns past this
    summary_window=6,                        # cap on messages in the verbatim tail
)
LLMTask(name="long-chat", history_processors=[summarizer])
```

More on the summarizer and its building blocks: [Context and Memory → Add compaction to your own task](context-and-memory.md#how-do-i-add-compaction-to-my-own-task).

## The agent as a pipeline node

Because an `LLMTask` is an ordinary zrb task, it sits in a DAG between deterministic steps. Its final answer is pushed to [XCom](../tasks/context-and-xcom.md) under the task's name, and downstream tasks consume it like any other output:

```python
fetch_ticket >> triage_with_llm >> route_to_team
```

**Often you need no tool at all.** When a deterministic step already produced the context, hand it to the model through the `message` template. The command's output *is* the input to the decision:

```python
from zrb import cli, CmdTask, LLMTask, Task, Tpl

diff = cli.add_task(CmdTask(name="collect-diff", cmd="git diff --staged"))

review = cli.add_task(
    LLMTask(
        name="review",
        upstream=[diff],
        message=Tpl(
            "Review this staged diff and list concerns, or reply 'LGTM':\n\n"
            "{ctx.xcom['collect-diff'].pop()}"
        ),
    )
)

def act(ctx):
    ctx.print(ctx.xcom["review"].pop())  # page, comment on the PR, block the commit…

act_task = cli.add_task(Task(name="act", action=act))

diff >> review >> act_task
```

Fetch with deterministic code, reason with the LLM, act with deterministic code. Reach for a **custom tool** only when the agent must pull *more* data mid-reasoning (query your database, call an API) rather than being handed everything up front. [`examples/agent-in-pipeline`](../../examples/agent-in-pipeline) combines the pipeline shape with an in-process tool.

For an **interactive** variant, swap `LLMTask` for `LLMChatTask` and seed the command's output into its `system_prompt` so the user can converse about it: see [Programming the Prompt → Seeding a chat with context](prompts.md#seeding-a-chat-with-context).

To chain tasks and pass values between them, see [Dependencies and Flow](../tasks/dependencies-and-flow.md) and [Context and XCom](../tasks/context-and-xcom.md).

## Related

- [Chat](chat.md): the same agent in the terminal, and its commands
- [Programming the Prompt](prompts.md): string, template, callable, `PromptManager`
- [LLMTask API Reference](llm-task-reference.md) and [LLMChatTask API Reference](llmchat-task-reference.md): constructor parameters and builder methods
- [Tools](tools.md), [Skills](skills.md) and [Sub-agents](sub-agents.md): the three ways to add abilities
- [Models](models.md) and [Context and Memory](context-and-memory.md): model routing, compaction and memory
- [Recipes](recipes.md): tested snippets for the common changes
- [LLM Component Registries](component-registries.md): change the defaults of every chat in a project
- [Hooks](hooks.md), [Permission Policy](permissions.md) and [Custom UI](custom-ui.md): lifecycle, safety and interface
- [Programming the Voice](programming-the-voice.md): dictation and speech from Python
- [Triggers & Schedulers](../tasks/triggers-and-schedulers.md): run the agent on a schedule or an event
- [LLM Chat Request Lifecycle](../architecture/chat-request-tour.md): how a turn flows end to end
- Runnable examples: [`examples/agent-in-pipeline`](../../examples/agent-in-pipeline), [`examples/live-context`](../../examples/live-context), [`examples/model-tiering`](../../examples/model-tiering)
- [Choosing Between Agent Harnesses](harness-comparison.md): why the agent-as-pipeline-node matters, against other agents
- [LLM models settings](../configuration/llm-models.md): model, provider, rate-limit and retry settings

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Programming the Agent
