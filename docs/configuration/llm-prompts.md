🔖 [Documentation Home](../README.md) > [Configuration](README.md) > [LLM Configuration](llm-config.md) > Prompts

# LLM System Prompts

What the system prompt is built from, and every way to change it.

## Table of Contents

- [System Prompts & Identity](#system-prompts--identity)
  - [Identity Variables](#identity-variables)
  - [Prompt Customization Hierarchy](#prompt-customization-hierarchy)
  - [Overridable Prompts](#overridable-prompts)
  - [Prompt Component Configuration](#prompt-component-configuration)
  - [Prompt Profile (matching the prompt to the model)](#prompt-profile-matching-the-prompt-to-the-model)
  - [Programmatic Prompt Customization](#programmatic-prompt-customization)
- [Related](#related)

---

## System Prompts & Identity

### Identity Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_ASSISTANT_NAME` | Display name for AI assistant | `Zrb` |
| `ZRB_LLM_ASSISTANT_JARGON` | Tagline or motto | Root group description |
| `ZRB_LLM_ASSISTANT_ASCII_ART` | ASCII banner art name | `default` (built-in) |
| `ZRB_ASCII_ART_DIR` | Directory for custom ASCII art files | `.zrb/ascii-art` |

### Prompt Customization Hierarchy

First found wins:

| Priority | Location | Description |
|----------|----------|-------------|
| 1 (highest) | `ZRB_LLM_PROMPT_DIR` | `<name>.md` in that directory (default `.zrb/llm/prompt`), looked up in the project and home search paths |
| 2 | `ZRB_LLM_PROMPT_<NAME>` | Environment variable, e.g. `ZRB_LLM_PROMPT_PERSONA` |
| 3 | `ZRB_LLM_BASE_PROMPT_DIR` | Shared/org directory |
| 4 (lowest) | Package default | Built-in prompts |

### Overridable Prompts

All built-in markdown prompts live under `src/zrb/llm/contracts/shared/markdown/` and can be overridden through the hierarchy above:

- `persona`
- `principle`
- `workflow`
- `example`
- `profile` (always resolves as `profile.{name}.md`; see [Prompt Profile](#prompt-profile-matching-the-prompt-to-the-model))
- `conversational_summarizer`
- `conversational_summarizer_fork`
- `message_summarizer`
- `file_extractor`
- `repo_extractor`
- `repo_summarizer`
- `web_summarizer`
- `memory_reviewer`
- `memory_week`
- `finish_nudge`
- `shell_judge`
- `side_question`
- `conversation_namer`
- `barge_in`
- `emotion_live`
- `speech_repair`
- `speech_structured`
- `multimodal_audio`
- `multimodal_image`

### Prompt Component Configuration

The system prompt is an **ordered list of sections**; what each section holds, what is deliberately *not* a section, and how to compose them from Python are explained in [Programming the Prompt → Rung 5](../agent/prompts.md#rung-5--composing-sections-with-promptmanager).

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_INCLUDE_SECTIONS` | Comma-separated, order-sensitive list of sections to include. Remove a name to drop a section; rewrite the list to reorder. The set is fixed: an unknown (e.g. misspelled) name logs a warning at compose time and is skipped. Programmatic twin: `CFG.LLM_INCLUDE_SECTIONS` (a `list[str]`) | `persona,principle,workflow,example,profile,system_context,project_context` |
| `ZRB_LLM_PROMPT` | Comma-separated extra prompts appended after every built-in section — the env twin of `prompt_registry`. Empty means none. Content that won't fit a comma value (callables, structured middleware) belongs in `zrb_init.py` via `prompt_registry`. See [LLM Component Collections](../agent/component-registries.md). | (empty) |
| `ZRB_LLM_INJECT_PROJECT_INSTRUCTIONS_ENABLED` | When `on`, the `project_context` section carries the *content* of the project's `AGENTS.md` / `CLAUDE.md` / `GEMINI.md`, not just a list of paths. The file nearest the working directory is inlined first and gets the byte budget first. A file that only points at another one (`CLAUDE.md` holding `@AGENTS.md`) is listed as a pointer rather than inlined when the prompt carries what it names; a pointer is never allowed to spend the budget its target needs, and is inlined only when the target still does not fit. A symlinked or hardlinked instruction file is never inlined. `README.md` is never inlined: it is documentation to search, not rules to obey. Off restores the list-only behavior. | `on` |
| `ZRB_LLM_PROJECT_INSTRUCTIONS_MAX_BYTES` | Byte budget for the inlined instructions. At least 512 bytes: below that nothing is inlined, so a budget too small for the nearest file inlines nothing instead of injecting broader rules without it. At 512 and above the nearest file is truncated to fit rather than dropped, and inlining stops at the first file that does not fit, so broader files stay listed by path only. The read is bounded by the budget, and an `@path` inside an inlined file — or inside a path the block prints — is shown as a path rather than expanded. | `24000` |

```bash
# Strip demonstrations and project context (e.g. for benchmark runners).
export ZRB_LLM_INCLUDE_SECTIONS="persona,workflow,system_context"

# Personality-only: just persona.
export ZRB_LLM_INCLUDE_SECTIONS="persona"

# Keep project rules in the prompt, but only point at large ones.
export ZRB_LLM_INJECT_PROJECT_INSTRUCTIONS_ENABLED=on
export ZRB_LLM_PROJECT_INSTRUCTIONS_MAX_BYTES=8000
```

### Prompt Profile (matching the prompt to the model)

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_PROFILE` | Prompt profile: `minimal`, `standard`, `capable`, or `auto`. Swaps the `profile` section and, for `minimal` only, drops the delegate (sub-agent) tools. An unrecognized value falls back to `standard` | `auto` |

What each profile changes and how `auto` reads a model id: [Programming the Prompt → Rung 7](../agent/prompts.md#rung-7--file-backed-sections-and-profiles).

### Programmatic Prompt Customization

Each task exposes its `PromptManager` as `task.prompt_manager`; `prompt_registry` in `zrb_init.py` sets the default every task starts from. Appending content, per-turn live context, and overriding a built-in prompt file are covered in [Programming the Prompt](../agent/prompts.md) (rungs 5–7); the lookup chain a file override follows is the [hierarchy above](#prompt-customization-hierarchy).

> 💡 To restrict which built-in tools the agent sees (`ZRB_LLM_TOOLS`), see [LLM Tools & Extensions → Restricting the Toolbox](llm-tools.md#restricting-the-toolbox-zrb_llm_tools).

## Related

- [Prompts](../agent/prompts.md): writing and overriding prompts
- [Prompts (architecture)](../architecture/2-extension-surface/prompts.md): how the system prompt is composed
- [Skills](../agent/skills.md): methodology the prompt can point at
- [LLM Configuration](llm-config.md): the other LLM settings pages

---

🔖 [Documentation Home](../README.md) > [Configuration](README.md) > [LLM Configuration](llm-config.md) > Prompts
