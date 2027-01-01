🔖 [Documentation Home](../README.md) > Configuration

# Configuration Reference

Every zrb setting, its default and what it does, in one place. Guides name a setting and link here; they do not restate its row.

## Table of Contents

- [How zrb reads a setting](#how-zrb-reads-a-setting)
- [Which page has my setting?](#which-page-has-my-setting)
- [Related](#related)

## How zrb reads a setting

- **Environment first.** Each setting is an environment variable with the `ZRB_` prefix (`ZRB_LLM_MODEL`). A white-labeled build uses its own prefix.
- **Or assign it in Python.** In `zrb_init.py`, `CFG.LLM_MODEL = "..."` sets the same value. Read the setting when you use it, not at import time.
- **Mistakes fail fast.** A typo in a name or an uncastable value raises at the assignment, and a mistyped variable warns at startup. See [How mistakes are caught](env-vars.md#how-mistakes-are-caught).
- **Look up the live value.** `zrb config explain` prints every setting with its current value; `--keyword <text>` filters.

To add a setting of your own to zrb, see [Config](../architecture/2-extension-surface/config.md).

## Which page has my setting?

| I want to configure… | Page |
| --- | --- |
| Logging, init files, directories, task timings, CLI colors, the web UI, the diff editor | [General Environment Variables](env-vars.md) |
| Which model, provider, API key, rate limit, retry | [LLM Models, Providers & Rate Limits](llm-models.md) |
| The system prompt, identity, prompt profile | [LLM System Prompts](llm-prompts.md) |
| History summarization, memory storage, turn trace, rewind | [LLM Conversation Context](llm-context.md) |
| Web search and fetch, browser, hooks, skills, LSP, worktrees, the shell judge, the sandbox | [LLM Tools & Extensions](llm-tools.md) |
| The terminal UI: aliases, colors, themes | [LLM Chat TUI](llm-tui.md) |
| Timeouts, polling intervals, size caps | [LLM Timeouts & Limits](llm-limits.md) |
| Dictation, spoken replies, camera, screenshots | [LLM Voice and Camera](llm-voice-camera.md) |

The LLM pages are also indexed on [LLM Configuration](llm-config.md), with the headings of each.

## Related

- [Environments](../tasks/environments.md): environment variables for your own tasks, not zrb's settings
- [Config (architecture)](../architecture/2-extension-surface/config.md): how `CFG` resolves a value and how to add a setting
- [White-labeling](../operations/white-labeling.md): changing the prefix and the root group name
- [Component Registries](../agent/component-registries.md): the Python-side registries for tools, prompts, skills and hooks
- [Extending zrb](../extending-zrb.md): choosing between a setting, a registry entry, a hook and a plugin
- [Technical Specs](../technical-specs/README.md): the exact mechanisms the memory and history settings control

---

🔖 [Documentation Home](../README.md) > Configuration
