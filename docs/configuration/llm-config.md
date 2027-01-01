🔖 [Documentation Home](../README.md) > [Configuration](README.md) > LLM Configuration

# LLM Configuration

Index of the settings for zrb's AI features, one page per area. Zrb talks to LLMs through `pydantic-ai`, so OpenAI, Anthropic, Google Vertex, Ollama, DeepSeek and more work out of the box.

`Model`, `ModelSettings`, and the `capabilities` list accepted by `LLMTask`/`LLMChatTask` (see [Model, Model Settings & Capabilities](../agent/llmchat-task-reference.md#model-model-settings--capabilities)) are pydantic-ai's own types, passed through unchanged; [pydantic-ai's documentation](https://ai.pydantic.dev) is the source of truth for what each provider accepts. These pages cover the zrb-side knobs on top: routing, credentials, rate limits, and the defaults zrb applies first.

## Table of Contents

- [Pages](#pages)
- [Related](#related)

## Pages

| Page | Covers |
|---|---|
| [LLM Models, Providers & Rate Limits](llm-models.md) | [Core LLM Routing](llm-models.md#core-llm-routing), [Rate Limiting & Token Budgets](llm-models.md#rate-limiting--token-budgets), [Model Autocomplete](llm-models.md#model-autocomplete), [Retry Configuration](llm-models.md#retry-configuration) |
| [LLM System Prompts](llm-prompts.md) | [System Prompts & Identity](llm-prompts.md#system-prompts--identity) |
| [LLM Conversation Context](llm-context.md) | [Summarization Thresholds](llm-context.md#summarization-thresholds), [Memory & Notes Storage](llm-context.md#memory--notes-storage), [Rewind & Snapshots](llm-context.md#rewind--snapshots) |
| [LLM Tools & Extensions](llm-tools.md) | [Search Engine Configuration](llm-tools.md#search-engine-configuration), [Web Fetch Configuration](llm-tools.md#web-fetch-configuration), [Browser Tool Configuration](llm-tools.md#browser-tool-configuration), [LLM Hooks Configuration](llm-tools.md#llm-hooks-configuration), [Skill & Agent Search Configuration](llm-tools.md#skill--agent-search-configuration), [LSP Server Selection](llm-tools.md#lsp-server-selection), [Git Worktrees](llm-tools.md#git-worktrees), [Shell Command Judge](llm-tools.md#shell-command-judge), [Restricting the Toolbox (`ZRB_LLM_TOOLS`)](llm-tools.md#restricting-the-toolbox-zrb_llm_tools), [Sandbox Configuration](llm-tools.md#sandbox-configuration) |
| [LLM Chat TUI](llm-tui.md) | [TUI Debugging](llm-tui.md#tui-debugging), [Slash Command Aliases](llm-tui.md#slash-command-aliases), [TUI Color Styles](llm-tui.md#tui-color-styles) |
| [LLM Timeouts & Limits](llm-limits.md) | [Timeout Configuration](llm-limits.md#timeout-configuration), [Interval & Delay Configuration](llm-limits.md#interval--delay-configuration), [Size & Limit Configuration](llm-limits.md#size--limit-configuration) |
| [LLM Voice and Camera](llm-voice-camera.md) | [Voice and Camera](llm-voice-camera.md#voice-and-camera) |

## Related

- [General Environment Variables](env-vars.md): the settings that are not about the LLM
- [Component Registries](../agent/component-registries.md): registering tools, prompts, skills and hooks in Python
- [Models](../agent/models.md): choosing and tiering models in code
- [Agent](../agent/README.md): the guides these settings configure
- [Recipes](../agent/recipes.md): common changes to `zrb llm chat`, each in a few lines
- [Your first chat](../get-started/first-chat.md): connect a model and hold a first conversation
- [Installation](../get-started/installation.md): install zrb and check it works

---

🔖 [Documentation Home](../README.md) > [Configuration](README.md) > LLM Configuration
