🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > Prompts

# Prompts

> **Tier 2 · Extension surface** · Code: `src/zrb/llm/capabilities/prompt/` · Read first: [The LLM Turn](../1-spine/llm-turn.md)

The system prompt tells the model who it is, how to work, and what machine and project it is working in. This page covers how zrb builds that prompt from a few markdown files and two pieces of code. The one idea to take away: the system prompt stays the same from turn to turn, and anything that changes each turn goes into the user's message instead.

## Table of Contents

- [Design](#design)
  - [The problem](#the-problem)
  - [Principles](#principles)
  - [Invariants](#invariants)
- [Realization](#realization)
  - [The parts](#the-parts)
  - [How it runs](#how-it-runs)
  - [Variations](#variations)
  - [Change it here](#change-it-here)
- [See Also](#see-also)

## Design

### The problem

The prompt is read by the model on every request, so small mistakes here cost on every turn:

- **Cost.** Providers cache the start of a request only when its bytes are identical to last time. One changing line near the top, like the time, stops the whole history from being cached.
- **Model size.** zrb runs on everything from a 3B local model to a frontier hosted one. A long rulebook drowns a small model; a terse one wastes a capable one.
- **Ownership.** Users, projects and deployments all want to change the wording, and each needs a clear place to do it without forking zrb.
- **Truth.** Facts about the machine and project (OS, tools, `AGENTS.md`) must match reality. Written as prose, they drift.

### Principles

1. **Seven fixed sections: rules in files, facts in code.** `persona`, `principle`, `workflow`, `example` and `profile` are markdown files. `system_context` and `project_context` are built in Python from the real environment. There is no registry of arbitrary sections, so the whole prompt can be read from five files and two functions. → [ADR-0047](../../adr/adr-0047.md)

2. **The cached prefix stays byte-stable.** The system prompt carries only facts that hold for the whole session. Time, git state, todos, mode and the memory block go into a `<live-context>` block appended to the user's turn, so the system prompt and all earlier turns stay cacheable. → [ADR-0042](../../adr/adr-0042.md)

3. **Only the profile section varies by model.** `LLM_PROFILE` picks one of three files, `profile.minimal.md`, `profile.standard.md` or `profile.capable.md`. The other sections are shared plain markdown with no conditional markers, so every model gets the same safety baseline. → [ADR-0050](../../adr/adr-0050.md), [ADR-0047](../../adr/adr-0047.md)

4. **A rule lives where it can be enforced.** Permissions and tools enforce actions; a tool's docstring explains that tool; skills carry domain method. The prompt keeps only general judgment. A new prompt rule must say why it cannot live lower down. → [ADR-0048](../../adr/adr-0048.md)

5. **Resolve at compose time, and layer additions.** Section list, file overrides and extra prompts are read each time the prompt is composed, not when the manager is built. Extra prompts are deltas over a shared registry, so a later change to config or the registry still shows up. → [ADR-0071](../../adr/adr-0071.md)

### Invariants

| Must stay true | If it breaks | Pinned by |
| --- | --- | --- |
| The default prompt carries all seven sections in the shipped order | The model silently loses part of its operating context | `test/llm/capabilities/prompt/test_section_composition.py::test_default_prompt_uses_the_shipped_sections_in_order` |
| The system prompt contains no per-turn state | The prefix changes every turn and nothing is cached, not even history | `test/llm/capabilities/prompt/test_system_context.py::TestSystemContext::test_system_context_excludes_volatile_state` |
| Live context is appended to the end of the user's turn | Volatile state ends up in the prefix, or loses its recency | `test/llm/engine/agent/run/test_runner_history.py::test_run_agent_appends_live_context_to_user_turn` |
| The `profile` section follows the active profile | A capable model gets the default rulebook, with no error | `test/llm/capabilities/prompt/test_manager.py::test_profile_section_uses_the_active_profile` |
| An unknown section name is skipped, not fatal | A config typo crashes every run | `test/llm/capabilities/prompt/test_manager.py::test_unknown_section_names_are_ignored` |
| Extra prompts given as a callable are resolved on every compose | Values captured at build time go stale | `test/llm/capabilities/prompt/test_registry.py::test_manager_resolves_callable_each_compose` |
| A sub-agent inherits no main-agent sections unless it asks | Every sub-agent silently takes on the main persona | `test/llm/orchestration/subagent/manager/test_manager_building.py::test_sub_agent_manager_without_inherit_sections_skips_inheritance` |
| A bundled agent inherits only the sections that fit its role: none takes `persona` or `example`, and the read-only ones take `principle` alone | A reviewer told it is the main assistant, to make the change, and to ask the user it cannot reach | `test/llm/orchestration/subagent/manager/test_manager_loading.py::test_a_bundled_agent_inherits_only_what_fits_its_role` |

## Realization

### The parts

```mermaid
flowchart TD
    Sections[CFG.LLM_INCLUDE_SECTIONS] --> PM[PromptManager]
    Sources[section files, renderers, prompt_registry] --> PM
    PM -->|compose_prompt| Sys[resolve_system_prompt]
    PM -->|create_live_context| Live[user turn]
    Sys -->|instructions| Agent[create_agent]
```

| Part | Where | What it is responsible for |
| --- | --- | --- |
| `PromptManager` | `src/zrb/llm/capabilities/prompt/manager.py` | Resolves the section list, chains the sections as middleware, appends extra prompts, and renders the live-context block |
| `get_prompt` | `src/zrb/llm/contracts/shared/prompt_text.py` | Loads one file section through the override chain and fills its placeholders. A `{CFG_<KEY>}` in a section — bundled, or a user's own override — renders `CFG.<KEY>` when it holds a number or a switch, so a prompt names a limit rather than copying a value that goes stale. A string setting is left as written: the text goes to the model, and a credential is a string. The three string names a prompt could always use are listed in the module, a caller's own replacement beats them, and a name that does not fill stays visible instead of emptying into a hole |
| Section files | `src/zrb/llm/contracts/shared/markdown/` | The wording of the five file sections. Other files here serve summarizers, extractors and speech, not the main prompt |
| `active_profile` | `src/zrb/llm/capabilities/prompt/profile.py` | Turns `LLM_PROFILE` (and the model, for `auto`) into a profile name |
| `system_context` | `src/zrb/llm/capabilities/prompt/system_context.py` | Session-stable facts: OS, working directory, tools, model notes, sandbox |
| `create_project_context_prompt` | `src/zrb/llm/capabilities/prompt/claude.py` | Lists project docs and inlines `AGENTS.md` / `CLAUDE.md` / `GEMINI.md` nearest first within `LLM_PROJECT_INSTRUCTIONS_MAX_BYTES` |
| `create_skill_replacements` | `src/zrb/llm/capabilities/prompt/claude.py` | Fills the skill catalogue placeholders inside `workflow` |
| `PromptRegistry`, `prompt_registry` | `src/zrb/llm/capabilities/prompt/registry.py` | The shared default list of extra prompts, read from `CFG.LLM_PROMPT` lazily |
| `render_live_context` | `src/zrb/llm/capabilities/prompt/live_context/context.py` | The per-turn lines (time, git, todos, mode) and the memory block |
| `render_memory_block`, `render_memory_delta` | `src/zrb/llm/capabilities/prompt/memory_context.py` | The `<memory>` block and the per-turn `<memory-delta>` |
| `resolve_system_prompt` | `src/zrb/llm/orchestration/task/shared_getters.py` | Composes the prompt for one run |
| `create_agent` | `src/zrb/llm/engine/agent/common.py` | Passes the finished string to `pydantic_ai.Agent` as `instructions` |

`get_prompt` and the section files sit at L0, under `shared/`, while the composition stays at L1. Reading a section and filling its placeholders is pure lookup: it needs `CFG` and the filesystem, and knows nothing about how sections are ordered. A tool that builds its own small agent — a summarizer, an extractor — needs a system prompt, and `tool/` may not import `prompt/`; putting the lookup between them is what keeps the two packages from importing each other (ADR-0050).

### How it runs

`LLMTask` composes the prompt fresh on every turn. The manager's model is bound when the chat session starts and again by the `/model` command, so a switch picks the right profile on the next turn.

```mermaid
sequenceDiagram
    participant T as LLMTask
    participant P as PromptManager
    participant G as get_prompt
    participant A as create_agent
    T->>P: compose
    P->>G: load each file section
    G-->>P: section text
    P-->>T: system prompt
    T->>A: build agent with prompt
```

Inside `compose_prompt`, the manager:

1. reads `active_sections`: the instance's `include_sections` if set, else `CFG.LLM_INCLUDE_SECTIONS`;
2. builds the placeholder values: the assistant name, and the skill catalogue from `create_skill_replacements`;
3. turns each section into a middleware: a file loader for the five file sections, a renderer for `system_context` and `project_context`, and a warning for an unknown name;
4. appends the extra prompts last, then runs the chain.

`get_default_prompt` looks for a file section in this order: a project or home override at `<dir>/.zrb/llm/prompt/<name>.md` (the relative path is `LLM_PROMPT_DIR`; the project walk and the home check follow `LLM_SEARCH_PROJECT_ENABLED` and `LLM_SEARCH_HOME_ENABLED`), then the `ZRB_LLM_PROMPT_<NAME>` environment variable, then `LLM_BASE_PROMPT_DIR`, then the packaged file. Only the packaged file is cached, so an edited override shows up on the next compose.

Separately, before each turn `LLMTask` asks the manager for the live-context block, and `run_agent` passes it to `append_live_context`, which adds it after the user's text. A `UserPromptSubmit` hook's `additionalContext` joins the same block, through `add_hook_context`, as a `<hook-context source="UserPromptSubmit">` section just before the closing tag (a block made for it alone when the turn has no other live context), with any `<live-context>` or `<hook-context>` tag in the hook's text rendered as text, so the hook cannot close the block and have what follows read as the user's; the user's message is never edited, and `split_live_context` still returns it alone. `SessionStart`, `PreCompact` and `PostCompact` contexts are different: they open the history as a system-prompt part (`_with_session_context`, `_prepend_system_context`) rather than riding a user turn.

### Inspect it

`zrb llm system-prompt` runs the composition above and writes the result to stdout — the whole assembled prompt, after every override, registry prompt and middleware, for the configured model (or the one named with `--model`). It writes nothing else, so it is meant to be redirected:

```bash
zrb llm system-prompt > /tmp/prompt.md
```

That is the file a model which takes a system prompt *by path* should be handed — see [Claude Compatibility](../../llm/claude-compatibility.md) for what a CLI driver does with it. The per-turn `<live-context>` block is not in it: that is state, rendered into the latest user message, not instructions.

### Variations

| Case | Where it is decided | What is different |
| --- | --- | --- |
| A deployment pins its own section list | `PromptManager(include_sections=...)` or `ZRB_LLM_INCLUDE_SECTIONS` | That list and order replace the default; omissions are the deployment's choice |
| `LLM_PROFILE=auto` | `resolve_profile` in `src/zrb/llm/capabilities/prompt/profile.py` | The model id picks the profile by declared size; an id that declares nothing gets `standard` |
| The `minimal` profile | `active_profile`, read again at tool registration | Also drops the delegate tools — see [Tools](tools.md) |
| First turn, or after compaction | `LLMTask` and `summarize_history` | The memory block is added to live context, or re-emitted so the summary carries it |
| A sub-agent with `inherit_sections` | `src/zrb/llm/orchestration/subagent/building.py` | A temporary `PromptManager` composes only those sections, then the agent's own body is appended. Being single-turn, it folds live context into its system prompt when `system_context` is among them — never the memory block, because the store is one agent's record and the delegate may run another model: a sub-agent asks for a claim through `SearchMemory` |
| A custom per-turn fact | `PromptManager.add_live_context` | Rendered inside `<live-context>`, never in the system prompt |
| Plan mode, or memory on/off | `src/zrb/llm/orchestration/common_tools.py` | Changes which tools are registered; no prompt section switches on or off |

### Change it here

| To… | Open | Then run |
| --- | --- | --- |
| Change the wording of a section | `src/zrb/llm/contracts/shared/markdown/` | `test/llm/capabilities/prompt/test_prompt_mandates.py` |
| Change a profile adjustment | `src/zrb/llm/contracts/shared/markdown/profile.capable.md` (and its two siblings) | `test/llm/capabilities/prompt/test_profile.py` |
| Change how `auto` picks a profile | `src/zrb/llm/capabilities/prompt/profile.py` | `test/llm/capabilities/prompt/test_profile.py` |
| Change the default section order | `src/zrb/config/mixins/llm/prompt.py` | `test/llm/capabilities/prompt/test_config_defaults.py` |
| Change override lookup | `src/zrb/llm/contracts/shared/prompt_text.py` | `test/llm/capabilities/prompt/test_default_prompt.py` |
| Change session facts | `src/zrb/llm/capabilities/prompt/system_context.py` | `test/llm/capabilities/prompt/test_system_context.py` |
| Change per-turn live context | `src/zrb/llm/capabilities/prompt/live_context/context.py` | `test/llm/capabilities/prompt/live_context/test_live_context_delta.py` |
| Change extra-prompt layering | `src/zrb/llm/capabilities/prompt/registry.py` | `test/llm/capabilities/prompt/test_registry.py` |
| Change sub-agent inheritance | `src/zrb/llm/orchestration/subagent/building.py` | `test/llm/orchestration/subagent/manager/test_manager_building.py` |

## See Also

- [The LLM Turn](../1-spine/llm-turn.md) — where the composed prompt enters the run
- [History & Compaction](../3-peripheral-flow/history-and-compaction.md) — how the memory block survives summarization
- [Sub-agents](sub-agents.md) — inherited sections and a child's own prompt
- [Programming the Prompt](../../llm/programming-the-prompt.md) — the user-facing guide to overriding and extending
- [LLM Configuration](../../configuration/llm-config.md) — section, directory and profile settings

🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > Prompts
