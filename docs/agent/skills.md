🔖 [Documentation Home](../README.md) > [Agent](README.md) > Skills

# Skills

A skill is a file of know-how the agent loads only when a job needs it: a release checklist, a review method, how your team writes migrations. Read this page to write one, decide where it lives, and control how it loads. It is also the home of the Claude Code `SKILL.md` format, which zrb reads unchanged.

## Table of Contents

- [What is a skill, and when do I want one?](#what-is-a-skill-and-when-do-i-want-one)
- [Write your first skill](#write-your-first-skill)
- [The skill file](#the-skill-file)
- [Where do skills live?](#where-do-skills-live)
- [Bundle scripts and reference files](#bundle-scripts-and-reference-files)
- [Compose and restrict skills](#compose-and-restrict-skills)
- [Write a skill in Python, or register one from `zrb_init.py`](#write-a-skill-in-python-or-register-one-from-zrb_initpy)
- [Which skills ship with zrb?](#which-skills-ship-with-zrb)
- [Related](#related)

## What is a skill, and when do I want one?

The model always sees each skill's **name and description**. It loads the **body** only when it decides the skill applies (the `ActivateSkill` tool), or when you type `/<skill-name>` in the chat. So a skill costs a line of context until it is used.

| You want to… | Use | Why |
| --- | --- | --- |
| Give the agent a method for a kind of job, loaded on demand | **A skill** | Cheap until needed |
| Tell the agent a fact or rule that always applies | `AGENTS.md`, `CLAUDE.md` or a system-prompt addition ([Prompts](prompts.md)) | Always in context |
| Hand a separable job to a worker with its own context and tool list | A [sub-agent](sub-agents.md) | Isolation |
| Give the agent an ability to act (call an API, query a database) | A [tool](tools.md) | A skill only instructs, it does not execute |
| Run code when something happens, regardless of what the model chooses | A [hook](hooks.md) | Deterministic |

## Write your first skill

Create `.zrb/skills/release-notes/SKILL.md` in your project (the tested version is [Recipes → Add a skill](recipes.md#add-a-skill)):

```markdown
---
name: release-notes
description: Draft release notes from the git log since the last tag.
---
Run `git describe --tags --abbrev=0`, then `git log <tag>..HEAD --oneline`.
Group the commits into Features, Fixes and Other, one line each.
```

- **The model** can now activate it when you ask for release notes.
- **You** can run it directly with `/release-notes`. Anything you type after the command reaches the body as `$ARGUMENTS`.
- **The description is the trigger.** Describe the *work* ("Draft release notes from the git log"), not the topic ("release stuff"), because that sentence is what the model matches against.

## The skill file

A skill is a `SKILL.md`, or any `*.skill.md`. Its optional YAML frontmatter sets how it behaves:

| Field | Meaning |
| --- | --- |
| `name` | The skill's identifier and its `/name` command. Without it zrb uses the first `#` heading, then the directory name |
| `description` | What the skill is for; the model matches on it |
| `user-invocable` | Default `true`. `false` hides it from the `/` menu |
| `disable-model-invocation` | `true` stops the model activating it on its own; only you can |
| `argument-hint` | Shown in autocomplete, for example `[filename]` |
| `allowed-tools` | Tools usable without a permission prompt while the skill is active (list or comma-separated string) |
| `model` | Model used while the skill runs |
| `context` | `fork` runs the skill in a sub-agent instead of the current context |
| `agent` | Sub-agent type to use when `context` is `fork` |
| `preload` | Skill names whose bodies render with this one, ahead of it (list or comma-separated string) |
| `hooks` | [Hooks](hooks.md) the skill brings with it, in Claude's `hooks:` format |

**Arguments in the body.** When you invoke `/name some words`, zrb substitutes them in one pass:

- `$ARGUMENTS` is everything typed after the command.
- `$1`, `$2`, … and `$ARGUMENTS[N]` are positional.
- `$name`, `${name}` and `${name:-default}` are named arguments; the default stands in when you leave one out.
- A body that names none gets the typed arguments appended as `ARGUMENTS: …`. Other `$` text (a shell `$PATH`, a regex) is left alone.

## Where do skills live?

| You want the skill available… | Put it in |
| --- | --- |
| In one project | `.zrb/skills/<name>/SKILL.md`, or `.claude/skills/…` (zrb walks from the filesystem root down to the current directory) |
| In every project you open | `~/.zrb/skills/` or `~/.claude/skills/` |
| Through a plugin you install or ship | the plugin's `skills/` directory ([Plugins](plugins.md)) |
| From a directory you name | `ZRB_LLM_EXTRA_SKILL_DIRS` |

- **The nearest directory wins a name clash.** A project skill named like a home or built-in skill replaces it. The full order is in [Search Priority](../configuration/llm-tools.md#search-priority).
- **Claude Code's skills load as they are.** `~/.claude/skills/` works, and so does Claude Code's `skills/synced/<bucket>/<name>/SKILL.md` directory, where Claude Code stores skills downloaded from a claude.ai account. A skill you wrote wins a name clash with a synced one. Synced skills are files Anthropic ships and rewrites, so they carry the trust of anything else on disk.
- **One directory for both tools.** Claude Code reads `$CLAUDE_CONFIG_DIR` when set, else `~/.claude`. Point zrb at the same place with `export ZRB_LLM_CONFIG_DIR_NAMES=".claude:.zrb:$CLAUDE_CONFIG_DIR"`. An absolute entry is a root of its own, scanned once; the variable *replaces* the default list, so keep `.claude` and `.zrb` if you still want them. The separator is `;` on Windows.
- **zrb does not sandbox a skill.** A skill asks the model for commands; those run under your [permission policy](permissions.md) like any others.

## Bundle scripts and reference files

A skill in its own directory, with a `SKILL.md` (or `SKILL.py`) entry point, can carry other files: scripts, templates, configuration, reference documents.

```mermaid
flowchart LR
    Root[".zrb/skills/"] --> Skill["my-deploy-skill/"]
    Skill --> Def["SKILL.md"]
    Skill --> Scripts["scripts/"]
    Skill --> Conf["deploy-config.yaml"]
    Scripts --> Deploy["deploy.sh"]
    Scripts --> Rollback["rollback.sh"]
```

- **Discovered on activation.** `/my-deploy-skill` or `ActivateSkill` returns the skill directory and a listing of these companion files next to the body, and paths in the body are relative to that directory.
- **Only dedicated directories.** A flat `*.skill.md` shares its directory with other skills, so companions would be ambiguous and are not listed.
- **The walk is bounded.** It descends five levels, skips hidden directories and the usual noise (`node_modules`, `venv`, `__pycache__`), does not follow symlinked directories, and lists at most 200 files.

## Compose and restrict skills

- **Preload a dependency.** `preload: [git-summary]` renders that skill's body ahead of this one in the same response, so it costs no extra round trip. Chains go three levels deep, and an unknown or user-only name is reported and skipped while the skill itself still works.
- **Activate at start.** `active_skills=[...]` on an `LLMTask` or `LLMChatTask` pre-activates named skills for the session (wrap an entry in `Tpl` to resolve it against the context).
- **Cap the catalogue.** The skill catalogue in the system prompt lists the first `LLM_MAX_SKILLS_IN_CATALOG` skills, user skills before installed ones. Beyond that the model finds the rest with `SearchSkill`.
- **Narrow what is visible.** `ZRB_LLM_SKILLS="code-review,commit-helper"` keeps only the named skills; an empty value means all. Skills you register in `zrb_init.py` are always visible. See [LLM Component Registries](component-registries.md#three-configuration-channels).

## Write a skill in Python, or register one from `zrb_init.py`

Use Python when the body has to be computed, for example from the repository's current state. A `SKILL.py` (or `*.skill.py`) module exposes a `Skill` as `skill`, `SKILL`, or the return value of `get_skill()`:

```python
# .zrb/skills/deploy-checklist/SKILL.py
from zrb.llm.capabilities.skill.manager import Skill

skill = Skill(
    name="deploy-checklist",
    path=".",
    description="Checklist to run before deploying the current branch.",
    content_factory=lambda: f"Deploy target: {read_target()}\n1. Run the tests.\n2. ...",
)
```

`content_factory` is called at activation time, so the body reflects the state then. To register a skill without a file, add it to the shared registry from `zrb_init.py`:

```python
from zrb import skill_registry
from zrb.llm.capabilities.skill.manager import Skill

skill_registry.add_skill(
    Skill(name="my-skill", path=".", description="...", content="The instructions.")
)
```

`path` is the directory the skill reads relative to. The registry and manager methods (`add_skill`, `set_skills`, `remove_skill`, `scan`, `reload`, `get_skill`) are in [LLM Component Registries](component-registries.md#manager-and-registry-methods).

## Which skills ship with zrb?

- **Core skills, always on**: `core-coding`, `core-design`, `core-diagram`, `core-research`, `core-writing`.
- **Optional skills**, on by default, off with `ZRB_LLM_BUILTIN_SKILLS_ENABLED=off`: `debug`, `git-summary`, `init`, `refactor`, `research`, `review`, `skill-creator`, `testing`.

`skill-creator` is an interactive guide that writes a new skill with you. Override any built-in by placing a skill of the same name closer to your project.

## Related

- [Recipes → Add a skill](recipes.md#add-a-skill): the tested snippet
- [Sub-agents](sub-agents.md): the sibling extension point, with the same file conventions
- [Tools](tools.md): `ActivateSkill` and `SearchSkill`
- [Claude Code Compatibility](claude-compatibility.md): what else from a Claude Code setup loads, and where zrb differs
- [Plugins](plugins.md): ship skills in a plugin
- [Hooks](hooks.md): the `hooks:` block in a skill's frontmatter
- [LLM Component Registries](component-registries.md): `skill_registry`, `SkillManager` and the `ZRB_LLM_SKILLS` twin
- [Skill & Agent Search Configuration](../configuration/llm-tools.md#skill--agent-search-configuration): directories, toggles and priority
- [Skills & Commands architecture](../architecture/2-extension-surface/skills-and-commands.md): how one skill file becomes a tool activation and a slash command
- [Programming the Agent](llm-tasks.md): `active_skills` and the other task-level controls
- [Models](models.md): give a skill its own model
- [LLMChatTask API Reference](llmchat-task-reference.md): `active_skills` and the component slots
- [LLM prompt settings](../configuration/llm-prompts.md): settings that shape the system prompt

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Skills
