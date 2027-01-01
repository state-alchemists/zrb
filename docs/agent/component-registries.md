🔖 [Documentation Home](../README.md) > [Agent](README.md) > LLM Component Registries

# LLM Component Registries: Registries, Managers and the Three Channels

Skills, sub-agents, hooks, extra prompts and tools are five **component families** built the same way and configured through the same three channels. Learn this page once and every family behaves predictably. Read it when you want to change the defaults of **every** chat and task in a project, not just one task.

## Table of Contents

- [Which channel do I use?](#which-channel-do-i-use)
- [The one mental model](#the-one-mental-model)
- [The five component families](#the-five-component-families)
- [Three configuration channels](#three-configuration-channels)
- [Resolution order](#resolution-order)
- [Deferred defaults: seeds, deltas and lazy reads](#deferred-defaults-seeds-deltas-and-lazy-reads)
- [Worked examples](#worked-examples)
- [Manager and registry methods](#manager-and-registry-methods)
- [`get_prompt(name)` vs `get_prompts()`](#get_promptname-vs-get_prompts)
- [Related](#related)

## Which channel do I use?

| You want to… | Channel | Example |
| --- | --- | --- |
| Restrict which skills, agents, hooks or tools are visible, or append a prompt line | **Environment variable** (`ZRB_LLM_*`) | `ZRB_LLM_SKILLS="code-review"` |
| Add, replace or remove a callable tool, a hook with a matcher, a skill or agent object | **`zrb_init.py`** (mutate a registry) | `tool_registry.append_tool(fn)` |
| Change one task or one chat only | **Task argument** or a method on the task | `task.append_tool(fn)` |

## The one mental model

Every family has three pieces:

| Piece | What it is | In code |
| --- | --- | --- |
| **`*Registry`** | The canonical shared collection, the *source of defaults*. One per process | `skill_registry`, `sub_agent_registry`, `hook_registry`, `prompt_registry`, `tool_registry` |
| **`*Manager` or host** | The per-task resolved view that actually runs. Its own `append`, `prepend` and `remove` ops layer over the resolved base without freezing it | `SkillManager`, `SubAgentManager`, `HookManager`, `PromptManager`, or an agent host (`LLMChatTask`, `LLMTask`, `SubAgentManager`) |
| **CFG twin** | The env-var face of the registry: `CFG.LLM_*` reads as `ZRB_LLM_*` | `LLM_SKILLS`, `LLM_AGENTS`, `LLM_HOOKS`, `LLM_PROMPT`, `LLM_TOOLS` |

The registry **stores** everything the family knows; the manager **consumes** it. `zrb_init.py` and env vars configure the registry (or a manager's view of it); a task argument overrides one host.

The singletons are bound to the shared registry. A manager you construct with `registry=None` gets a fresh, empty registry, except `PromptManager`, which falls back to `prompt_registry`.

## The five component families

| Family | Registry | Consumer | Collection kind | Mutation verbs | CFG twin |
| --- | --- | --- | --- | --- | --- |
| Prompts | `prompt_registry` | `PromptManager` | **Ordered** pipeline | `append_prompt`, `prepend_prompt`, `set_prompts`, `remove_prompt` | `LLM_PROMPT` |
| Tools | `tool_registry` | agent hosts | **Ordered** list | `append_tool`, `prepend_tool`, `set_tools`, `remove_tool` (plus `*_tool_factory`, `*_toolset_factory`) | `LLM_TOOLS` |
| Skills | `skill_registry` | `SkillManager` | **Unordered**, name-keyed | `add_skill`, `set_skills`, `remove_skill(name)` | `LLM_SKILLS` |
| Sub-agents | `sub_agent_registry` | `SubAgentManager` | **Unordered**, name-keyed | `add_agent`, `set_agents`, `remove_agent(name)` | `LLM_AGENTS` |
| Hooks | `hook_registry` | `HookManager` | **Event-keyed** accumulation | `add_hook`, `set_hooks(event, hooks)`, `remove_hook` | `LLM_HOOKS` |

What each twin means:

- **Prompts**: *content*. The extra sections appended after the built-ins. One prompt is a string, so the twin carries content, not a name list.
- **Tools, skills, sub-agents, hooks**: a *name allowlist*. Non-empty keeps only the named static tools, skills or agents visible, or dispatches only the named hooks.

The verbs differ by collection kind, and the split is deliberate:

- **Ordered** collections (prompts, tools): order is the semantics. Appends land at the end, prepends at the front, and there is no `add_` alias because `add` could not say where.
- **Name-keyed** collections (skills, agents) and **event-keyed** ones (hooks): the name, or the event, is the identity. `add_skill(mine)` is idempotent by name and `remove_skill("mine")` takes a name. `add_hook` accumulates onto an event, and `set_hooks(event, hooks)` swaps one event clean.

Per-family guides: [Tools](tools.md), [Skills](skills.md), [Sub-agents](sub-agents.md), [Hooks](hooks.md), [Programming the Prompt](prompts.md).

## Three configuration channels

Each channel does one thing.

### 1. Environment variables — name things

The `ZRB_LLM_*` twins restrict *which* members are visible or dispatched (or, for prompts, *what* gets appended). They are shallow on purpose: an env var names a thing, it cannot build one.

```bash
# Only the named skills, agents and hooks survive. For tools, the list narrows the
# static set; per-run tools (plan mode, ask, memory, task, MCP, ...) keep their gates.
export ZRB_LLM_SKILLS="code-review,commit-helper"
export ZRB_LLM_AGENTS="debugger,build-dispatcher"
export ZRB_LLM_HOOKS="memory-reviewer"
export ZRB_LLM_TOOLS="Shell,Read,Write,Grep,Glob"

# Prompts are content, so the twin is content too.
export ZRB_LLM_PROMPT="Always answer in British English.,Prefer git over GUI."
```

- **An empty twin means everything.** All built-in and discovered skills, agents, hooks and tools. Set it to list only what you want.
- **A twin restricts only the discovered and default layer.** Something you `add_*` or `set_*` in `zrb_init.py` is manual content and is always visible for skills and agents: env sets the baseline, code builds on it. Hooks form a single-layer registry, so `LLM_HOOKS` governs the whole of it.
- **`LLM_TOOLS` is narrower still.** It filters the registry's **static** tools only. Per-run tools (`EnterPlanMode` and `AskUserQuestion` on interactive runs, the memory tools, `RunZrbTask`, `ActivateSkill`, `MonitorProcess`, every MCP toolset) come from per-run factories, which `remove_tool` and `set_tools` do not touch. They keep their own gates (interactive, memory, spill, MCP config) regardless of the allowlist. To restrict those, use `tool_registry.set_tool_factories(...)` or `set_toolset_factories(...)` in `zrb_init.py`.
- **Independent toggles stay independent.** `LLM_BUILTIN_AGENTS_ENABLED`, `LLM_BUILTIN_SKILLS_ENABLED` and `HOOKS_ENABLED` gate the built-in bulk regardless of the allowlist.

### 2. `zrb_init.py` — build and replace things

Anything an env var cannot express (a callable tool, a name collision with a discovered skill, a hook with a matcher, a runtime dependency) belongs here. Mutate the registry directly:

```python
# zrb_init.py: runs once at CLI startup, before any task runs.
from zrb import hook_registry, prompt_registry, skill_registry, sub_agent_registry
from zrb.llm.orchestration.subagent.definition import SubAgentDefinition
from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.skill.manager import Skill

# Skills and sub-agents: add to what discovery found.
skill_registry.add_skill(
    Skill(name="my-skill", path=".", description="...", content="The instructions.")
)
sub_agent_registry.add_agent(
    SubAgentDefinition(
        name="my-agent", path=".", description="...", system_prompt="..."
    )
)

# A hook: attach to a lifecycle event; empty events means global.
async def guard(ctx) -> HookResult:
    return HookResult(success=True, output="ok")

hook_registry.add_hook(guard, events=[HookEvent.PRE_TOOL_USE])
```

Replace wholesale. `set_*` takes a concrete list **or** a zero-arg callable resolved at query time:

```python
skill_registry.set_skills(
    [Skill(name="only-this", path=".", description="...", content="...")]
)
prompt_registry.set_prompts(["Only these extra prompts run."])
```

Layer onto the shipped surface:

```python
from zrb.llm.contracts.shared.tool_registry import tool_registry

def my_special_tool(ticket_id: str) -> dict:
    """...: the parameters are what the model fills in, so no `ctx`."""

tool_registry.append_tool(my_special_tool)   # after the built-ins
tool_registry.remove_tool("EnterWorktree")   # or drop a shipped one by name
```

`zrb_init.py` (or a `ZRB_INIT_SCRIPTS` or `ZRB_INIT_MODULES` entry) is where user code runs at CLI startup. Customizing a family there means every `zrb llm chat` and `LLMTask` in the project sees it, exactly like registering a zrb task in `zrb_init.py`.

### 3. Per-task / instance arguments — override one host

A manager or host constructor argument overrides the registry for that instance only. The most common one is a task's `prompt_manager`:

```python
from zrb import LLMChatTask
from zrb.llm.capabilities.prompt.manager import PromptManager

task = LLMChatTask(
    name="chat",
    # `prompts` comes after the built-in sections; `include_sections=[]`
    # drops those, so this text is the whole system prompt.
    prompt_manager=PromptManager(prompts=["Just this one bot."], include_sections=[]),
)
task.append_tool(my_special_tool)   # this task only (defined in the snippet above)
```

Per-instance mutations (`task.append_tool`, `task.prompt_manager.append_prompt`) affect **that** manager's resolved list and never reach the shared registry.

**A single-component slot works the same way, after construction.** A task's component slots (`prompt_manager`, `hook_manager`, `llm_limiter`, `history_manager`, `sandbox`, `permissions`, `markdown_theme`, `model_getter`, `model_renderer`) are settable properties. A `zrb_init.py` that runs after a built-in task is defined can replace one wholesale:

```python
from zrb.builtin import llm_chat
from zrb.llm.capabilities.prompt.manager import PromptManager

llm_chat.prompt_manager = PromptManager(
    prompts=["Just this one bot."], include_sections=[]
)
```

This is channel 3 for one component instead of a collection: the same "override one host" idea, spelled as a property assignment because there is exactly one of it (rules R7 and R8 in [Framework Conventions](../contributing/framework-conventions.md)). A wrong type raises `TypeError` naming the expected class, at the assignment.

## Resolution order

Components resolve by **layering**, not winner-take-all. Each layer falls through to the one below and adds its own deltas to the result:

```
manager deltas: append, prepend and remove ops        layered over ↓
manager's own value: constructor arg, prompts= / .prompts =   (falls through ↓ when unset or None)
        ↓
registry contents: discovered + manual                (everything zrb_init.py added)
        ↓
CFG twin (ZRB_LLM_* env var)                          (restricts the default and discovered layer; empty = all)
        ↓
code default                                          (lowest)
```

- **`PromptManager(prompts=None)` reads `prompt_registry` live** on every query. Unless `zrb_init.py` mutated the registry, the registry's own default resolves `CFG.LLM_PROMPT`, and the empty list is the code backstop.
- **A manager's deltas replay over that live value.** Registry or env changes made *after* an append stay visible.
- **Assigning replaces the layer.** `manager.prompts = [...]` (or passing `prompts=`) replaces that layer's own value and clears its deltas. On the registry the same operation is `prompt_registry.set_prompts(...)`, after which the layer below is ignored.
- **Skills, sub-agents and hooks layer the same way, with one difference.** Their manager reads only the registry passed to it: `SkillManager(registry=None)` (likewise `SubAgentManager`, `HookManager`) starts from a fresh, empty registry, not the shared one. Pass `registry=skill_registry` (or `sub_agent_registry`, `hook_registry`) to read the shared collection.

## Deferred defaults: seeds, deltas and lazy reads

Three behaviors keep the registry the source of truth without copying:

- **Seeds are lazy.** Tools, the heavy family (resolving the built-ins transitively imports `pydantic_ai`), ship as a *seed*: a stored zero-arg callable run the first time the registry is read, not at import. Skills, agents and hooks are discovered by their managers on first load, equally deferred. So `import zrb` never pays for content you do not use.
- **Deltas replay over the resolved base; nothing freezes.** `append_prompt`, `prepend_prompt` and `remove_prompt` on a registry or manager are stored as ordered ops and replayed over the freshly resolved base on every read. A seed (or the `CFG.LLM_PROMPT` twin) keeps being honored underneath, so a later env change shows up in the appended prompts too. Tools are the one exception: their lazy seed materializes on first access, because the point of the seed is to keep heavy imports out of `import zrb`.
- **CFG twins are read at resolve time, not startup.** Changing `ZRB_LLM_TOOLS` (or `CFG.LLM_TOOLS`) takes effect on the next query, with no re-import.

## Worked examples

**Pin the toolbox an agent may touch.** The static tools are narrowed to these six. Per-run tools (plan mode, ask, memory, task, skill, monitor, MCP) keep their own switches:

```bash
export ZRB_LLM_TOOLS="Shell,Read,Write,Grep,Glob,TodoWrite"
```

**Ship an org skill catalogue by name.** Keep discovery, narrow visibility:

```bash
export ZRB_LLM_SKILLS="code-review,commit-helper,oncall-handbook"
```

**Run a nightly hook roster.** Hooks are global by default; gate them:

```bash
export ZRB_LLM_HOOKS="memory-reviewer"
```

**Append org-wide instructions without touching a task:**

```bash
export ZRB_LLM_PROMPT="Never quote stock without a warehouse."
```

## Manager and registry methods

All of these are exported from `zrb`: the classes `SkillManager`, `SubAgentManager`, `HookManager`, `SkillRegistry`, `SubAgentRegistry`, `HookRegistry`, `ToolRegistry`, and the shared instances `skill_manager`, `sub_agent_manager`, `hook_manager`, `skill_registry`, `sub_agent_registry`, `hook_registry`, `tool_registry`. Beside the mutation verbs in [the families table](#the-five-component-families), the managers have:

| Method | `SkillManager` | `SubAgentManager` | `HookManager` |
| --- | --- | --- | --- |
| `search_dirs` (read/write property) | Directories scanned, in priority order. Setting it replaces the defaults | same | same |
| `scan(search_dirs=None)` | Discover from disk now. Manual registrations are kept | same; a manual definition wins a name clash | Runs the hook factories, then loads from disk. Manual hooks are kept |
| `reload()` | Re-scan after config or file changes. Manual registrations survive | same | Clears **every** hook, then re-runs factories and re-loads from disk. A hook added with `add_hook` is lost; register it from `add_hook_factory` to survive |
| Lookup | `get_skill(name)`, `get_skill_content(name)` (the instruction text, or `None`) | `get_agent_definition(name)` | none |

Scanning is lazy: nothing is read from disk until the first lookup, so `scan()` is only needed to force it.

**`SubAgentManager`** can also build what a definition describes:

- `create_agent(name, ctx=None, yolo=None)` returns a ready-to-run pydantic-ai `Agent`, or `None` for an unknown name.
- `create_llm_chat_task(name, ctx=None)` returns an `LLMChatTask` using that sub-agent's persona, or `None`.

**`HookManager`** runs hooks outside a chat too:

- `await execute_hooks(event, event_data, session_id=None, metadata=None, ...)` returns each hook's raw execution result.
- `await execute_hooks_simple(event, event_data, session_id=None, metadata=None)` returns them flattened into `HookResult` objects.
- `await shutdown(grace_seconds=2.0, drain=False, drain_seconds=None, drain_cap_seconds=None, on_drain=None)` cancels pending background hooks, waits up to `grace_seconds` for them to stop, and returns the names of the hooks it cancelled. With `drain=True` it first lets them run to completion for `drain_seconds` (`grace_seconds` when `None`, extended to a pending agent hook's own timeout but never past `drain_cap_seconds` when given), and cancels only what is left. `on_drain`, when given, is called with the names of the hooks the drain waits for, before it waits. If it raises, the hooks are still cancelled and the error is raised after.

**`ToolRegistry`** has two methods beyond its verbs:

- `apply_to(host)` appends every tool, tool factory and toolset factory to a host (`LLMChatTask`, `LLMTask`, `SubAgentManager`).
- `set_seed(seed)` installs the lazy default list, the one `ZRB_LLM_TOOLS` filters. It is refused once a seed is in use: a registry that was only read, or only changed, still takes one. A seed that arrives late is folded in behind whatever was registered first: an append still runs last, a prepend still runs first, a `remove_tool` stays removed, and a list replaced by `set_tools` stays replaced. zrb sets it in `llm/engine/agent/tool_seed.py`.

## `get_prompt(name)` vs `get_prompts()`

Two lookalikes, one letter apart, resolved differently:

- **`zrb.llm.contracts.shared.prompt_text.get_prompt(name)`** is the **section resolver**. It finds a *markdown file* (persona, principle, workflow, …) by name on the prompt lookup path (`ZRB_LLM_PROMPT_DIR`, then env, then base dir, then the package). Composition uses it, and sections are fixed.
- **`.get_prompts()`** (plural) on `PromptRegistry` is the **registry accessor**. It returns the ordered *extra middleware list* configured with `set_prompts` and `append_prompt`.

`get_prompt` answers "what does the *persona* section read?". `get_prompts` answers "what *extra* content is appended after the sections?".

## Related

- [Tools](tools.md), [Skills](skills.md), [Sub-agents](sub-agents.md), [Hooks](hooks.md) and [Programming the Prompt](prompts.md): the per-family guides
- [Recipes](recipes.md): tested snippets that use these channels
- [LLM Tools & Extensions configuration](../configuration/llm-tools.md): the env twins, search directories and toggles
- [LLM System Prompts configuration](../configuration/llm-prompts.md): `ZRB_LLM_PROMPT`, `ZRB_LLM_INCLUDE_SECTIONS` and the override chain
- [LLMChatTask API Reference](llmchat-task-reference.md): the per-task builder methods and component slots
- [Custom UI and Approval Channels](custom-ui.md): the per-task channel for UIs
- [Framework Conventions](../contributing/framework-conventions.md): the naming and verb rules (R1–R13) behind these registries
- [Config architecture](../architecture/2-extension-surface/config.md): how `CFG` twins are read
- [Extending zrb](../extending-zrb.md): which extension point fits what you want
- [Programming the Agent](llm-tasks.md): the per-task view of the same capabilities
- [Configuration](../configuration/README.md): how settings are read, and which page has each one
- [LLM configuration](../configuration/llm-config.md): the index of every `ZRB_LLM_*` setting

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > LLM Component Registries
