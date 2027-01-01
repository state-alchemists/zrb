🔖 [Documentation Home](../README.md) > [Agent](README.md) > Plugins

# Plugins

Package a capability once and share it: skills, sub-agents and hooks as a plain directory, or tools, triggers, models and chat customizations as an installed Python package. This page covers both kinds and tells you which to pick.

## Table of Contents

- [Which kind of plugin](#which-kind-of-plugin)
- [Directory plugins: skills, agents and hooks](#directory-plugins-skills-agents-and-hooks)
- [Python plugins: the `zrb.plugin` API](#python-plugins-the-zrbplugin-api)
  - [Loading a plugin](#loading-a-plugin)
  - [Check the version first](#check-the-version-first)
  - [Customizing the chat: `on_chat`](#customizing-the-chat-on_chat)
  - [One example for each kind of plugin](#one-example-for-each-kind-of-plugin)
  - [What `zrb.plugin` offers](#what-zrbplugin-offers)
  - [Version policy](#version-policy)
  - [Keeping a plugin on the API](#keeping-a-plugin-on-the-api)
- [Related](#related)

## Which kind of plugin

| I want to share… | Use | Mechanism |
| --- | --- | --- |
| Skills, sub-agents or hooks written as files, including Claude Code plugins | A **directory plugin** | Add its parent directory to `ZRB_LLM_PLUGIN_DIRS` |
| A tool, a trigger, a model getter, a chat customization, or anything needing Python | A **Python plugin** | An installed package named in `ZRB_INIT_MODULES`, importing only from `zrb.plugin` |
| One tool or hook for one project | Neither | Write it in `zrb_init.py` ([Tools](tools.md), [Hooks](hooks.md#define-hooks-in-python)) |

## Directory plugins: skills, agents and hooks

Set `ZRB_LLM_PLUGIN_DIRS` to a colon-separated (semicolon on Windows) list of paths:

```bash
export ZRB_LLM_PLUGIN_DIRS="/opt/zrb-plugins:/home/user/my-plugins"
```

Each listed path is a directory **of** plugins. A plugin is a subdirectory carrying a `.claude-plugin/plugin.json` manifest; its `skills/` and `agents/` are loaded:

```text
/opt/zrb-plugins/
└── my-plugin/
    ├── .claude-plugin/plugin.json
    ├── skills/
    └── agents/
```

- **Claude's own layouts are read too.** zrb reads a plugin checked out directly, a plugin a marketplace checkout publishes under `plugins/<plugin>/` (the marketplace manifest's `source` decides; a marketplace may also publish skills from its own root), and an installed plugin unpacked under `cache/`.
- **Installed plugins are located through `installed_plugins.json`.** It records the `installPath`, because the cache path carries a version directory no fixed pattern can guess. When a marketplace checkout and an installed copy publish the same skill, the installed copy wins.
- **Hooks are the exception.** They are read from `hooks.json` and `hooks/` directly under each listed path, not from inside each plugin ([Hooks → Where hooks live](hooks.md#where-hooks-live)).
- **Plugins inside a config directory** (`<config dir>/plugins/<plugin>/skills/` and `agents/`) are found the same way; discovery paths are on [Skills](skills.md) and [Sub-agents](sub-agents.md).

## Python plugins: the `zrb.plugin` API

A plugin is code that lives in its own repository and extends zrb: a tool, a hook, a skill, a trigger, a model, a face for the chat. `zrb.plugin` is the one module a plugin imports from. Its names are promised to keep working under a version number, so a plugin does not break when zrb moves a class from one directory to another.

Reach for it instead of `zrb.llm.capabilities.hook` or `zrb.llm.engine.agent`: those paths are zrb's internals and change whenever a layer is reshaped. A plugin that imported them carried a `try`/`except ImportError` ladder per name; with `zrb.plugin` it carries none. The design is recorded in [ADR-0092](../adr/adr-0092.md).

### Loading a plugin

`ZRB_INIT_MODULES` takes importable module names, comma-separated (a colon also separates them). zrb imports each one at startup, before the `zrb_init.py` files it discovers (see [Environment Variables](../configuration/env-vars.md)).

A plugin is an installed package, and the package is its own init module: the name to give is `zrb_nudge`. `import zrb_nudge` runs the package's `__init__.py`, so that file is where the plugin registers — `require_plugin_api` first, then its tools, tasks and hooks:

```bash
pip install zrb-nudge
export ZRB_INIT_MODULES=zrb_nudge
zrb llm chat
```

Naming the package rather than a module inside it keeps one entry point and leaves the package free to add modules around it. Any importable module is legal here, including a submodule, when a package wants its `__init__.py` to stay cheap.

#### Keep the package importable without zrb

A package that also ships a console command of its own has to import on a machine where zrb is absent. Keep the registration in a private module and import it only when the facade is there:

```python
try:
    import zrb.plugin  # noqa: F401
except ModuleNotFoundError as missing:
    if missing.name not in ("zrb", "zrb.plugin"):
        raise
else:
    from my_plugin import zrb_side  # noqa: F401
```

The `missing.name` test separates the two absences. No zrb at all, or a zrb older than the facade, falls through and the console command still runs. A zrb that is installed but broken raises, and the error says so. Swallowing every `ModuleNotFoundError` registers nothing and reports nothing.

Code that is not an importable package goes in `ZRB_INIT_SCRIPTS` as an absolute path instead: a single file of tasks, a checkout with no `pyproject.toml`. Both variables may be set, and zrb loads the modules first.

A plugin that raises while loading is reported with its file, line and exception type, and zrb carries on. Set `ZRB_INIT_STRICT` to make the failure fatal.

### Check the version first

Call `require_plugin_api` before anything else the plugin imports from zrb:

```python
from zrb.plugin import require_plugin_api

require_plugin_api(1, 0, plugin="zrb-nudge")
```

It returns silently when the installed zrb offers at least that API, and raises `PluginApiError` (an `ImportError`) when it does not. The message says who is asking, what it needs, what zrb provides, which zrb is installed, and whether to upgrade zrb (the plugin is newer) or the plugin (zrb has moved to a newer major):

```text
zrb-nudge needs zrb plugin API 1.3, but zrb 4.19.1 provides 1.0. Upgrade zrb.
```

`require_plugin_api` lives in the module that loads nothing else, so the check works even on a zrb whose other names have changed. `PLUGIN_API_VERSION` is the `(major, minor)` pair zrb provides.

### Customizing the chat: `on_chat`

`zrb llm chat` is registered as a stand-in that loads the real chat task, with pydantic-ai behind it, only when a command addresses it. A plugin that imported the task to add a tool would undo that, and every `zrb` command would pay for it. `on_chat` hands over the work instead of the task:

```python
from zrb.plugin import on_chat


def add_tools(task):
    task.append_tool(my_tool)


on_chat(add_tools)
```

The callback runs once, in registration order, when the task loads, before anyone else sees it. If the task has already loaded, it runs at once. Annotate the parameter with `LLMChatTask` (exported from `zrb.plugin` for that) when you want completion on it. The same mechanism is described in [ADR-0031](../adr/adr-0031.md).

### One example for each kind of plugin

#### A tool

```python
from zrb.plugin import Capability, auto_approve, on_chat, tag


def lookup_ticket(ticket_id: str) -> str:
    """Return the title and status of a ticket."""
    return f"{ticket_id}: open"


tag(lookup_ticket, Capability.READ)


def add_ticket_tool(task):
    task.append_tool(lookup_ticket)
    task.prepend_tool_policy(auto_approve("lookup_ticket"))


on_chat(add_ticket_tool)
```

`tag` states what the tool may do, so plan mode and the permission policy can judge it; an untagged tool is `Capability.UNKNOWN`, which plan mode denies. `auto_approve(name)` approves calls without asking; leave it out for a tool that writes. `read_file_tool` and `run_shell_command_tool` are zrb's own `Read` and `Shell`, for a plugin that hands them to a sub-agent it builds.

#### A hook

```python
from zrb.plugin import HookContext, HookEvent, HookManager, HookResult, on_chat


def register_greeting(hooks: HookManager) -> None:
    async def greet(context: HookContext) -> HookResult:
        return HookResult()

    hooks.add_hook(greet, events=[HookEvent.SESSION_START])


on_chat(lambda task: task.append_hook_factory(register_greeting))
```

`HookConfig`, `HookType` and `AgentHookConfig` describe a hook declared as data (a command, a prompt or an agent) rather than a Python callable. `get_current_hook_manager()` returns the manager of the run that is executing, for code that fires or registers a hook from inside a tool.

#### A skill

```python
from pathlib import Path

from zrb.plugin import Skill, skill_registry

skill_registry.add_skill(
    Skill(
        name="ticket-triage",
        path=str(Path(__file__).with_name("SKILL.md")),
        description="Triage a new ticket: label it, assign it, link duplicates.",
    )
)
```

A plugin registers a skill through `skill_registry`, the shared registry every chat reads. It does not use the skill manager, which is how zrb reads the registry back and may change shape.

#### A trigger

A trigger is a callable returning an async iterable; every item it yields becomes a user turn. It yields what the user would have typed:

```python
import asyncio

from zrb.plugin import InputProvenance, TriggerInput, on_chat


async def stand_up_reminder():
    while True:
        await asyncio.sleep(3600)
        yield TriggerInput(
            text="[REMINDER, not typed by the user] Ask whether the stand-up notes are written.",
            source=InputProvenance("reminder", modality="text"),
        )


on_chat(lambda task: task.append_trigger(stand_up_reminder))
```

`TriggerInput` is text with attachments and an `InputProvenance`, which says where the turn came from, so the chat does not treat a reminder as the user's own words. `TriggerMessage` is the lighter text-plus-attachments item, and a trigger that answers a pending approval or question yields a `TriggerReply`.

#### A model getter

```python
from zrb.plugin import model_resolver

previous = model_resolver.model_getter


def get_model(model):
    if model == "my-gateway":
        return build_gateway_model()
    return previous(model) if previous is not None else model


model_resolver.model_getter = get_model
```

zrb resolves every model name through `model_resolver`. Wrap the getter that is there, so two plugins compose, and return `model` unchanged for a name that is not yours. `ModelResolver` is the type, for annotations.

### What `zrb.plugin` offers

#### `zrb.plugin`

| Name | What it is |
| --- | --- |
| `PLUGIN_API_VERSION` | The `(major, minor)` this zrb provides |
| `PluginApiError` | Raised by `require_plugin_api`; an `ImportError` |
| `require_plugin_api` | Fail now, with directions, unless zrb offers the API version a plugin needs |
| `on_chat` | Run a callback on the chat task when it loads, without loading it |
| `LLMChatTask` | The chat task type, for annotating an `on_chat` callback (the same object as `zrb.LLMChatTask`) |
| `auto_approve` | A tool policy that approves calls to one tool, optionally by argument pattern |
| `Capability`, `tag` | What a tool may do (`READ`, `EDIT`, `EXECUTE`, `NETWORK`, `DELEGATE`, `META`), and the function that states it |
| `read_file_tool`, `run_shell_command_tool` | zrb's `Read` and `Shell` tools |
| `create_image_tool_return` | Build a tool result the model sees as an image |
| `BinaryContent` | The attachment type for image and audio bytes |
| `create_agent`, `run_agent` | Build and run an agent from a tool or hook, re-exported as they are |
| `get_run_llm_limiter` | The rate limiter of the run that is executing |
| `HookContext`, `HookEvent`, `HookManager`, `HookResult` | The lifecycle hook vocabulary |
| `HookConfig`, `HookType`, `AgentHookConfig` | A hook declared as data |
| `get_current_hook_manager` | The hook manager of the running session |
| `Skill`, `skill_registry` | A skill, and the registry that holds them |
| `TriggerInput`, `TriggerMessage`, `TriggerReply` | What a trigger yields: a turn with provenance, a turn with attachments, and an answer to a pending prompt |
| `InputProvenance` | Where a turn's input came from |
| `CFG` | The configuration singleton (the same object as `zrb.CFG`) |
| `AnyContext` | The task context type (the same object as `zrb.AnyContext`) |
| `model_resolver`, `ModelResolver` | How a model name becomes a model, and its type |

Where a name is also a top-level `zrb` export, `zrb.plugin.X is zrb.X`.

#### `zrb.plugin.ui`

For a plugin that puts the chat's questions somewhere else, such as a speech bubble or a phone.

| Name | What it is |
| --- | --- |
| `AnyApprovalChannel`, `ApprovalContext`, `ApprovalResult` | An approval channel, what it is asked, and what it answers |
| `AnyUIPicker`, `ChoiceSpec` | A picker that offers choices, and the shape of one choice |
| `StdUI` | The plain-terminal UI, as a fallback to delegate to |
| `AnyUI` | The UI contract (the same object as `zrb.AnyUI`) |

#### `zrb.plugin.media`

For a plugin that gives zrb a voice, an ear or an eye.

| Name | What it is |
| --- | --- |
| `SpeechConfig`, `enable_speech`, `AnySpeechBackend`, `SpeechAudio`, `get_speech_backend`, `is_speaking` | Speech output: its config, the switch that turns it on, the backend contract, the audio it produces, the configured backend, and whether it is speaking now |
| `CameraConfig`, `get_camera_backend`, `capture_photo` | Camera capture |
| `get_listen_mode` | How zrb listens: `hands_free`, `on_demand` or `off`, for the session that asks |
| `get_talk_command` | The command that starts and stops an on-demand recording (`/voice` unless renamed); empty if none |
| `get_remote_voice_url` | The face server's URL when the voice lives there, otherwise `None` |

### Version policy

`PLUGIN_API_VERSION` is `(major, minor)`:

- **A new name, member or optional parameter raises the minor.** A plugin written for `1.0` keeps working on `1.4`. A plugin that uses a `1.3` name calls `require_plugin_api(1, 3)`.
- **A removed or renamed name, a removed member, or a changed signature raises the major.** It is announced one release ahead: the old name keeps resolving, emits a `DeprecationWarning` that names its replacement, and stays until the next major. A plugin sees the warning in its own test run.
- **Each facade is pinned.** `test/plugin_api_snapshot.json` records every export's kind, signature, members, dataclass fields and enum members, and refuses to regenerate across a breaking change unless the major went up.
- **The core never imports `zrb.plugin`.** It is a layer plugins sit on; zrb's own code keeps using its internal modules.

Names a plugin needs that are not here yet are added in a minor release. Open an issue or a pull request that adds the name to the facade, and regenerate `test/plugin_api_snapshot.json` with the minor bump.

### Keeping a plugin on the API

A plugin that imports a deep `zrb.llm...` path again will break again. A test in the plugin's own repository can fail the build when one slips in:

```python
import ast
from pathlib import Path

ALLOWED_ZRB_PREFIXES = ("zrb.plugin",)
ALLOWED_ZRB_NAMES = {"zrb"}  # `from zrb import Task, cli, ...` is the stable top level


def _zrb_imports(path: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
        elif isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
    return [name for name in found if name == "zrb" or name.startswith("zrb.")]


def test_the_plugin_imports_only_the_plugin_api():
    package = Path(__file__).parents[1] / "src" / "my_plugin"
    offenders = {
        str(path): [
            name
            for name in _zrb_imports(path)
            if name not in ALLOWED_ZRB_NAMES
            and not name.startswith(ALLOWED_ZRB_PREFIXES)
        ]
        for path in package.rglob("*.py")
    }
    offenders = {path: names for path, names in offenders.items() if names}
    assert not offenders, f"import from zrb.plugin instead: {offenders}"
```

Utilities that have nothing to do with the chat (`zrb.util.file`, `zrb.git.commands`) are not part of this API; allow the ones you use by name.

## Related

- [Skills](skills.md): the `SKILL.md` format and discovery paths a directory plugin ships into
- [Sub-agents](sub-agents.md): the `AGENT.md` format a directory plugin ships into
- [Hooks](hooks.md): hook locations and `HookContext` / `HookResult`, which `zrb.plugin` re-exports
- [Tools](tools.md): write the tool a plugin registers
- [Permissions](permissions.md): `Capability` and `tag`, which a plugin tool needs so plan mode can judge it
- [Approval](approval.md): `auto_approve` and the approval channel contract a plugin can implement
- [Custom UI](custom-ui.md): the UI contract behind `zrb.plugin.ui`
- [Voice and Camera](voice-and-camera.md): the speech and camera backends behind `zrb.plugin.media`
- [Claude Code Compatibility](claude-compatibility.md): what differs from Claude Code plugins
- [Environment Variables](../configuration/env-vars.md): `ZRB_INIT_MODULES`, `ZRB_INIT_SCRIPTS`, `ZRB_INIT_STRICT`
- [Programming the Voice](programming-the-voice.md): write the speech, dictation or transport backend a plugin registers

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Plugins
