🔖 [Documentation Home](../README.md) > [Agent](README.md) > Models

# Models

Which model the agent runs on, how to route different work to different models from Python, and how to teach zrb what a private model can do. Read it when the default model is not the one you want, or when you put a gateway or a self-hosted model behind zrb.

Every setting (provider list, API keys, rate limits, retries) is in [LLM Models, Providers & Rate Limits](../configuration/llm-models.md). This page is the guide to using them.

## Table of Contents

- [Which model does zrb call?](#which-model-does-zrb-call)
- [How do I use a gateway or a self-hosted model?](#how-do-i-use-a-gateway-or-a-self-hosted-model)
- [How do I choose the model per task or per request?](#how-do-i-choose-the-model-per-task-or-per-request)
- [How do I tell zrb what a private model can do?](#model-capabilities)
- [Related](#related)

## Which model does zrb call?

zrb names three model tiers. Each is a `provider:model` string, and pydantic-ai resolves any provider it ships.

| Tier | Setting | Used for |
| --- | --- | --- |
| Main | `ZRB_LLM_MODEL` | The conversation, and sub-agents unless their definition names a model |
| Small | `ZRB_LLM_SMALL_MODEL` | Background work: summaries, the memory reviewer, naming a conversation. Falls back to the main model |
| Multimodal | `ZRB_LLM_MULTIMODAL_MODEL` | Describing an image for a text-only model. No fallback |

Switch the main model for the rest of a session with `/model <name>` (or `/set model <name>`), or for one run with `zrb llm chat --model <name>`. Reasoning effort is `ZRB_LLM_THINKING` or `--thinking`.

Credentials follow the model's vendor: a vendor's own variable (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, …), or `ZRB_LLM_API_KEY` when the vendor matches. The exact order, the provider table and the extras each provider needs are in [Which API Key Gets Used](../configuration/llm-models.md#which-api-key-gets-used) and [Supported Providers](../configuration/llm-models.md#supported-providers).

## How do I use a gateway or a self-hosted model?

Point zrb at any OpenAI-compatible endpoint with a base URL, a key and a bare model name. Ollama, OpenRouter, vLLM and LiteLLM all work this way.

```bash
export ZRB_LLM_BASE_URL=https://gateway.example.com/v1
export ZRB_LLM_API_KEY=sk-...
export ZRB_LLM_MODEL=my-model     # a bare name routes through the base URL
```

The tested version of this snippet is [Recipes → Use an OpenAI-compatible gateway](recipes.md#use-an-openai-compatible-gateway). A base URL serves every tier, whatever the model's prefix.

## How do I choose the model per task or per request?

Pick the mechanism by how much decides the model:

| You want… | Use | Where |
| --- | --- | --- |
| One model for one task | `model="provider:name"` on the task | [LLMChatTask API Reference → Model](llmchat-task-reference.md#model-model-settings--capabilities) |
| A model chosen per run from the context (cost, sensitivity, input length) | `model=lambda ctx: ...` | same |
| Tiering or A/B routing on the main agent | `model_getter` and `model_renderer` on the task | [Python API: Model Getter & Renderer](../configuration/llm-models.md#python-api-model-getter--renderer) |
| The same routing for sub-agents, the summarizer and every other internal agent | `model_resolver.model_getter` and `model_renderer` (global) | [Global fallback](../configuration/llm-models.md#global-fallback-model_resolvermodel_getter--model_renderer) |
| Your own names in the `/model` picker | `custom_model_names` on the task | [Model Autocomplete](../configuration/llm-models.md#model-autocomplete) |
| Different model settings (temperature, reasoning effort) | `model_settings=` (pydantic-ai's `ModelSettings`) | [LLMChatTask API Reference → Model](llmchat-task-reference.md#model-model-settings--capabilities) |
| A model for one skill or one sub-agent | `model:` in its frontmatter | [Skills](skills.md#the-skill-file), [Sub-agents](sub-agents.md#the-agent-file) |

A working tiering example that drops to cheaper models as a chat grows is in [`examples/model-tiering`](../../examples/model-tiering).

## Model capabilities

zrb keeps a per-model registry of what each model accepts: image, audio, video and document input, parallel tool calls, a context window. It decides whether to allow parallel tool calls, or whether an image sent to a text-only model goes through the multimodal fallback. It ships a name-pattern table (GPT-4o, Claude, Gemini, Llava, …). Teach it about a private model from `zrb_init.py`:

```python
from zrb.llm.contracts.util.capabilities import model_capabilities

model_capabilities.register(
    "my-private-model",
    supports_image_input=True,
    supports_parallel_tool_calls=False,
)
```

`register(pattern, **overrides)` takes a case-insensitive regex matched against the bare model name (the part after `provider:`) and any subset of the fields below. Unspecified fields keep their pattern-table values. The most recently registered entry wins on a match.

> **Not the `capabilities=` constructor argument.** `LLMTask` and `LLMChatTask` also take `capabilities`, a list of pydantic-ai's own `AbstractCapability` objects (`ProcessHistory`, `Thinking`, `WebSearch`, …). That is documented in [LLMChatTask API Reference → Model, Model Settings & Capabilities](llmchat-task-reference.md#model-model-settings--capabilities). This section is zrb's own registry.

### Capability fields

| Field | Type | Meaning |
| --- | --- | --- |
| `supports_image_input` | `bool` | Accepts image attachments |
| `supports_audio_input` | `bool` | Accepts audio attachments |
| `supports_video_input` | `bool` | Accepts video attachments |
| `supports_document_input` | `bool` | Accepts PDF, docx, xlsx, doc and xls as opaque binary. Plain-text formats always pass through |
| `context_window` | `int \| None` | Token window when known. The rate limiter caps the per-request budget at the smaller of this and `LLM_MAX_TOKEN_PER_REQUEST`. `None` keeps the configured budget |
| `supports_thinking_summary` | `bool` | Always reasons but returns a readable summary only when asked (Gemini 2.5 and 3). Makes `thinking` default to `True` when `LLM_THINKING` is unset |
| `supports_parallel_tool_calls` | `bool \| None` | `True` known good; `False` known to malform parallel calls, so zrb sets `parallel_tool_calls=False` at the provider level; `None` unknown, pass through |
| `supports_forced_tool_choice` | `bool \| None` | `False` means the endpoint accepts a forced tool choice and ignores it (the Ollama cloud tier), so a voice turn also accepts a prose reply; `None` unknown, treated as obeyed |

Field names mirror LiteLLM's `supports_*` conventions.

### Query the registry

```python
caps = model_capabilities.get("openai:gpt-4o")
if caps.supports_image_input:
    ...

if model_capabilities.supports_modality("openai:gpt-4o", "image"):
    ...
```

`get()` returns conservative defaults (`False` or `None`) for `None` or an unknown model, so read absence as "unknown, pass through", not "unsupported".

The default singleton is shared across the process. A test that needs isolation can instantiate `ModelCapabilityRegistry()` directly.

## Related

- [LLM Models, Providers & Rate Limits](../configuration/llm-models.md): every model setting, the provider table, rate limits and retries
- [Recipes](recipes.md): the gateway recipe as a tested snippet
- [LLMChatTask API Reference](llmchat-task-reference.md): the `model`, `model_settings` and `capabilities` constructor arguments
- [Context and Memory](context-and-memory.md): how the context window and the small model shape summarization
- [Sub-agents](sub-agents.md) and [Skills](skills.md): give one of them its own model
- [Voice and Camera](voice-and-camera.md): `ZRB_LLM_MULTIMODAL_MODEL` and audio-capable models for dictation
- [Harness Comparison](harness-comparison.md): provider reach compared with other agents
- [Chat](chat.md): `--model`, `/model` and `/set model` in the terminal
- [Programming the Agent](llm-tasks.md): choose a model per task in Python
- [Programming the Prompt](prompts.md): the profile `auto` picks from the model
- [LLMTask API Reference](llm-task-reference.md): the model parameters of `LLMTask`
- [LLM configuration](../configuration/llm-config.md): the index of every `ZRB_LLM_*` setting

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Models
