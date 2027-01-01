🔖 [Documentation Home](../README.md) > Get Started > Your First Chat

# Your First Chat

A ten-minute tutorial: you give zrb an API key, start `zrb llm chat`, ask the assistant to do something, approve one of its tool calls, and find where the conversation is saved. It assumes zrb is [installed](installation.md).

## Table of Contents

- [1. Set a provider key](#1-set-a-provider-key)
- [2. Start the chat](#2-start-the-chat)
- [3. Ask something that uses a tool](#3-ask-something-that-uses-a-tool)
- [4. Approve a tool call](#4-approve-a-tool-call)
- [5. Find your conversation again](#5-find-your-conversation-again)
- [Use another provider or a local model](#use-another-provider-or-a-local-model)
- [Where to go next](#where-to-go-next)
- [Related](#related)

## 1. Set a provider key

The core install already includes `zrb llm chat` for OpenAI and every OpenAI-compatible provider. Give it a key in your shell:

```bash
export OPENAI_API_KEY=sk-...
```

The variable lives in your shell session. Add the line to your shell profile to keep it.

## 2. Start the chat

```bash
zrb llm chat
```

A full-screen chat opens. Type a message at the bottom and press Enter. Useful first commands:

- `/help` lists every slash command.
- `/exit` (or `/q`) leaves the chat.

You can also start with a message, `zrb llm chat "What can you do?"`, or pipe one in, `echo "explain this" | zrb llm chat`, which prints the answer and exits.

## 3. Ask something that uses a tool

The assistant can read your files and run commands, so give it a task about the folder you started in:

```text
List the Python files in this folder and tell me what each one does.
```

It answers in steps: it reads the folder, opens files, then summarizes. Each step is a tool call (`LS`, `Read`, `Shell`, ...) shown in the transcript.

## 4. Approve a tool call

Calls that only read inside your working folder run without asking. A call that changes something, a shell command or a file edit, stops and asks you first. Try:

```text
Create a file named notes.txt that says "hello from zrb".
```

The prompt looks like this:

```text
  🎰 Executing tool 'Write'
       🎯 Creating notes.txt with a short greeting
       ...
  ❓ Allow tool Execution? (✅ Y | 🛑 n | 📝 e)?
```

- `y` runs the call.
- `n` denies it, and the assistant sees the denial.
- `e` lets you edit the arguments before it runs.

`/yolo` switches to auto-approving every call for the session. Leave it off until you trust the task. Who decides what asks is a policy you can change: see [Permission Policy](../agent/permissions.md).

## 5. Find your conversation again

zrb saves every conversation as it goes, under `~/.zrb/llm-history/` (`ZRB_LLM_HISTORY_DIR`). Name a session to come back to it:

```bash
zrb llm chat --session my-first-chat
```

Inside a chat, `/save <name>` copies the conversation to a name, `/load <name>` returns to one, and `/clear` starts a fresh session while the old one stays saved.

## Use another provider or a local model

Set `ZRB_LLM_MODEL` to `provider:model-name`, and the provider's own key variable:

```bash
export ZRB_LLM_MODEL=deepseek:deepseek-reasoner
export DEEPSEEK_API_KEY=...
zrb llm chat
```

- **A gateway or a local server** (Ollama, vLLM, LiteLLM): set `ZRB_LLM_BASE_URL`, and `ZRB_LLM_API_KEY` if it needs one.
- **Anthropic, Google, Groq and others** need their SDK first: `pipx install "zrb[anthropic]"`. See [Installation → Optional extras](installation.md#optional-extras).

Every provider, its model format and its credentials are in [Core LLM Routing](../configuration/llm-models.md#core-llm-routing) and [Supported Providers](../configuration/llm-models.md#supported-providers).

## Where to go next

- **Learn the chat**: [The chat](../agent/chat.md) covers every flag and slash command, attachments, sessions and `/rewind`.
- **Control what it may do**: [Permission Policy](../agent/permissions.md) and [Sandbox](../agent/sandbox.md).
- **Teach it your project**: put instructions in `AGENTS.md` or `CLAUDE.md`, see [Claude Code Compatibility](../agent/claude-compatibility.md).
- **Bend it to your needs**: [LLM Recipes](../agent/recipes.md) has tested snippets for a gateway, a custom tool, the persona, a skill and a sub-agent.
- **Put it in a pipeline**: [Programming the Agent](../agent/llm-tasks.md), with [`examples/agent-in-pipeline`](../../examples/agent-in-pipeline/README.md).
- **Browse everything**: the [Agent section index](../agent/README.md).

## Related

- [Installation](installation.md) — install zrb and the provider extras
- [Your First Pipeline](first-pipeline.md) — the other tutorial: tasks and dependencies
- [The Agent](../agent/README.md) — every page about `zrb llm chat` and the LLM tasks
- [LLM Configuration](../configuration/llm-config.md) — every `ZRB_LLM_*` setting
- [Extending zrb](../extending-zrb.md) — what to change, and where

---

🔖 [Documentation Home](../README.md) > Get Started > Your First Chat
