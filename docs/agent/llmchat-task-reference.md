🔖 [Documentation Home](../README.md) > [Agent](README.md) > LLMChatTask API

# LLMChatTask API Reference

Reference for `LLMChatTask`'s constructor and its post-construction builder API. `LLMChatTask` is zrb's interactive conversational task: unlike `LLMTask` (single-shot), it runs a multi-turn conversation in a full TUI, and lets you add tools, hooks and custom commands after construction. For how to use these parameters, start at [Programming the Agent](llm-tasks.md).

---

## Table of Contents

- [Constructor Parameters](#constructor-parameters)
- [Model, Model Settings & Capabilities](#model-model-settings--capabilities)
- [Seeding the Conversation](#seeding-the-conversation)
- [Builder API (Post-Construction)](#builder-api-post-construction)
- [Comparison with LLMTask](#comparison-with-llmtask)
- [Related](#related)

---

## Constructor Parameters

```python
from zrb import LLMChatTask

chat = LLMChatTask(
    name: str = ...,
    # Appearance
    color: int | None = None,
    icon: str | None = None,
    description: str | None = None,
    cli_only: bool = False,
    # Input & env
    input: list[AnyInput] | AnyInput | None = None,
    env: list[AnyEnv] | AnyEnv | None = None,
    # Conversation
    message: StrAttr | None = None,
    attachment: UserContent | list[UserContent] | Callable | None = None,
    system_prompt: Callable[[AnyContext], str | None] | str | None = None,
    prompt_manager: PromptManager | None = None,
    active_skills: StrListAttr | None = None,
    # Model — see Model, Model Settings & Capabilities, below
    model: Callable[[AnyContext], Model | str | None] | Model | None = None,
    model_settings: ModelSettings | Callable[[AnyContext], ModelSettings] | None = None,
    capabilities: list[AbstractCapability] | None = None,
    llm_limiter: LLMLimiter | None = None,
    model_getter: Callable | None = None,
    model_renderer: Callable | None = None,
    custom_model_names: StrListAttr | None = None,
    # Conversation management
    conversation_name: StrAttr | None = None,
    history_manager: AnyHistoryManager | None = None,
    history_processors: list[HistoryProcessor] | None = None,
    # Tools
    tools: list[Tool | ToolFuncEither] | None = None,
    toolsets: list[AbstractToolset] | None = None,
    tool_factories: list[Callable] | None = None,
    toolset_factories: list[Callable] | None = None,
    # Tool confirmation & approval
    tool_confirmation: AnyToolConfirmation = None,
    yolo: BoolAttr = False,
    approval_channel: AnyApprovalChannel | None = None,
    permissions: PermissionPolicyInput = None,
    sandbox: SandboxInput | BoolAttr = None,
    tool_policies: list[ToolPolicy] | None = None,
    response_handlers: list[ResponseHandler] | None = None,
    argument_formatters: list[ArgumentFormatter] | None = None,
    # Hooks — see Hook System, below
    hook_manager: HookManager | None = None,
    # UI & identity
    ui: AnyUI | None = None,
    ui_factory: Callable | None = None,
    include_default_ui: bool = True,
    interactive: BoolAttr = True,
    markdown_theme: Theme | None = None,
    # Assistant name/greeting/banner/tagline, slash-command aliases,
    # yolo_xcom_key, show_*_models — see UIConfig, below
    ui_config: UIConfig | None = None,
    # Extra commands & external drivers — see Custom UI Guide
    custom_commands: list[AnyCustomCommand] | None = None,
    triggers: list[Callable] | None = None,
    # Rewind (see Rewind & Snapshots in the LLM Configuration guide)
    enable_rewind: bool | None = None,
    snapshot_dir: StrAttr | None = None,
    # Flow control (inherited from BaseTask)
    execute_condition: bool | str | Callable = True,
    retries: int = 0,
    retry_period: float = 0,
    upstream: list[AnyTask] | AnyTask | None = None,
    fallback: list[AnyTask] | AnyTask | None = None,
    successor: list[AnyTask] | AnyTask | None = None,
)
```

> This list is not exhaustive. See the `LLMChatTask`/`LLMTask` source or `--help` for the full constructor parameter list, including readiness-check tuning and the other `BaseTask` flow-control parameters inherited unchanged.

---

## Model, Model Settings & Capabilities

`model`, `model_settings`, and `capabilities` are pydantic-ai's own types, passed straight through unchanged — zrb doesn't wrap or reinterpret them. For what `Model`/`ModelSettings` accept per provider, and the full catalogue of capability classes, see [pydantic-ai's documentation](https://ai.pydantic.dev).

- **`model`** — a model name string (`"openai:gpt-4o"`) or a pydantic-ai `Model` instance. See [LLM Models, Providers & Rate Limits](../configuration/llm-models.md) for the supported-provider list, credentials, and the task's own `model_getter`/`model_renderer` hooks for tiering or A/B routing.
- **`model_settings`** — a pydantic-ai `ModelSettings` (temperature, `openai_reasoning_effort`, …), or a callable taking the context for per-run values. See [Core LLM Routing](../configuration/llm-models.md#core-llm-routing) for the defaults zrb layers on top (`ZRB_LLM_THINKING`, `openai_reasoning_summary`, …).
- **`capabilities`** — a list of pydantic-ai `AbstractCapability` instances (`ProcessHistory`, `Thinking`, `WebSearch`, `PrepareTools`, …), pydantic-ai's own agent-extension mechanism. It replaced the `Agent(history_processors=...)` constructor kwarg pydantic-ai itself carried before 2.36. Do not confuse it with either of these zrb-specific things that share part of the name:
  - `history_processors` (below) — zrb's **own** history-rewriting pipeline (`append_history_processor`), which predates and is independent of pydantic-ai's `capabilities`/`ProcessHistory`.
  - the [Model Capabilities registry](models.md#model-capabilities) — zrb's per-model table of modality/parallel-tool-call support, unrelated to this constructor argument.

`custom_model_names`, and `ui_config`'s `show_ollama_models`/`show_pydantic_ai_models` fields, only affect the `/model` picker's autocomplete list in the chat TUI — see [Model Autocomplete](../configuration/llm-models.md#model-autocomplete).

`active_skills` pre-activates named skills for the session (skipping their normal on-demand discovery); wrap an entry in `Tpl` to resolve it against the context. See the skill catalogue notes under [Programming the Prompt → Rung 5](prompts.md#rung-5--composing-sections-with-promptmanager).

---

## Seeding the Conversation

Both `message` and `system_prompt` accept a `Tpl` or a callable, so you can hand the chat data produced by an upstream task before the user ever types. The rule of thumb:

- **`message`** — the *opening user turn*. Set it to send a first prompt automatically; leave it empty to drop the user straight into the TUI.
- **`system_prompt`** — *standing background* the user then converses against. This is where you put an upstream command's output when the whole point is to let the user ask questions about it.

A worked example — a `CmdTask`'s `git status` output handed to a chat as standing background — is in [Programming the Prompt → Seeding a chat with context](prompts.md#seeding-a-chat-with-context).

> **Note:** a plain string is a literal for both `system_prompt` and `message` — `{ ... }` stays untouched. To substitute, pass a callable (as above) or wrap the string in `Tpl`.

See **[Programming the Prompt](prompts.md)** for the full string → template → callable → `PromptManager` ladder.

---

## Builder API (Post-Construction)

After construction, `LLMChatTask` provides a fluent builder API for incremental configuration. All methods are available on the task instance.

Every ordered collection below (tools, toolsets, factories, processors, policies, handlers, formatters, triggers, custom commands, UIs) exposes the full R5 verb set: `append_X`, `prepend_X`, `set_X`s, `remove_X` — see [Framework Conventions](../contributing/framework-conventions.md). UI factories and approval channels are replaced by assigning their property (`ui_factories`, `approval_channels`) instead of a `set_X`s method. The snippets below show one or two verbs per collection for brevity, not the complete set.

### Component Slots

Every component a task may hold exactly one of is a settable property (R8) — this works even on an already-defined task, such as the built-in `llm_chat` from `zrb_init.py`:

```python
from zrb.builtin import llm_chat
from zrb.llm.capabilities.prompt.manager import PromptManager
from zrb.llm.presentation.ui import UIConfig

llm_chat.prompt_manager = PromptManager(prompts=["Just this one bot."])
llm_chat.hook_manager = my_hook_manager      # or None to go back to "fresh per run"; the web chat shares it across conversations
llm_chat.llm_limiter = my_llm_limiter        # or None for the shared default limiter
llm_chat.markdown_theme = my_rich_theme      # or None for the default
llm_chat.ui_config = UIConfig(assistant_name="Ada", exit_commands=["/bye"])
llm_chat.model_getter = my_model_getter      # or None to remove the hook
llm_chat.model_renderer = my_model_renderer  # or None to remove the hook
```

`history_manager`, `sandbox`, and `permissions` are the same kind of slot — see their own sections below. Assigning the wrong type raises `TypeError` naming the expected class, at the assignment site.

### UI Configuration

```python
chat.append_ui(my_ui)
chat.prepend_ui(another_ui)
chat.set_uis([my_ui, another_ui])
# Factories are invoked with 8 kwargs (ctx, llm_task, history_manager,
# ui_commands, initial_message, initial_conversation_name, initial_yolo,
# initial_attachments), plus custom_commands in an interactive session —
# accept **kwargs, or use create_ui_factory to wire them.
chat.ui_factories = [lambda **kw: MyUI(**kw)]   # settable property
chat.append_ui_factory(lambda **kw: OtherUI(**kw))
```

### Tools & Toolsets

```python
chat.append_tool(my_tool)
chat.append_tool_factory(lambda ctx: create_tool())
chat.append_toolset(my_toolset)
chat.append_toolset_factory(lambda ctx: create_toolset())
```

### Telling the LLM how to use a tool

Put per-tool guidance in the tool's docstring; put cross-cutting policy in `chat.prompt_manager.append_prompt(...)`. The full pattern, and why a docstring relocates token cost rather than removing it, is in [Tools → Telling the LLM how to use a tool](tools.md#telling-the-llm-how-to-use-a-tool).

### History Processors

```python
chat.append_history_processor(my_processor)
```

### Hook Factories

```python
chat.append_hook_factory(lambda hm: hm.add_hook(my_hook, events=[HookEvent.SESSION_START]))
chat.append_hook_factory(lambda hm: hm.add_hook(other_hook, events=[HookEvent.SESSION_END]))
```

> **Isolation differs from `LLMTask`:** `LLMChatTask` replays every factory onto a fresh `HookManager` per execution, while `LLMTask` keeps a persistent one. The details are in [Hooks → Scoped to one task](hooks.md#scoped-to-one-task-append_hook_factory).

### Stream Observers

```python
def on_event(event):
    if getattr(event, "event_kind", None) == "part_delta":
        ...  # a text delta, a tool call's arguments, ...

chat.append_stream_observer(on_event)
```

An observer is called with every event a run streams, after the UI, and may be async. It runs on the event loop for every delta, so it must return quickly; one that raises is logged and skipped. A delegated sub-agent's run does not reach it. Speech uses one to read a reply while it is written.

### Capability Factories

```python
chat.append_capability_factory(lambda ctx: [MyCapability()])
```

A factory builds [pydantic-ai capabilities](https://ai.pydantic.dev/) for each run from the task context, after the ones passed as `capabilities=`; returning an empty list adds none. Unlike an observer, a capability can change what the UI and the run see: emotion uses one to take the emoji out of the reply, streamed and final, while it is on. `prepend_capability_factory`, `set_capability_factories` and `remove_capability_factory` complete the list.

### Approval & Policy

```python
chat.approval_channels = [channel]   # settable property
chat.append_approval_channel(channel)
chat.prepend_tool_policy(policy)
chat.prepend_response_handler(handler)
chat.prepend_argument_formatter(formatter)
chat.permissions = my_permission_policy  # read/write property; also a constructor arg
chat.sandbox = my_sandbox_policy         # read/write property; also a constructor arg
```

See [Permission Policy](permissions.md) and [Sandbox](sandbox.md) for the accepted policy shapes, and [Customizing Tool Approval](approval.md) for writing tool policies, argument formatters (how the approval prompt shows a call) and response handlers (what an answer means). Each list also has `append_*`, `set_*` and `remove_*`.

### Triggers & Custom Commands

```python
chat.append_trigger(my_trigger)  # a callable returning an async iterable
chat.append_custom_command(my_command)
```

A custom command is a slash command added to the chat, listed in `/help`. There are two kinds:

- **`CustomCommand`** expands into a prompt for the LLM. `$name`, `${name}`, `${name:-default}` (the default stands in for an argument the user left out) and `$1`, `$2`, … are replaced with the arguments.
- **`ActionCommand`** runs a Python callable instead and starts no LLM turn. The callable receives the parsed arguments as a dict and the chat UI (`None` when there is none, as for the initial message of a non-interactive run), and returns the text to show the user, or `None` to show nothing.

```python
from zrb.llm.orchestration.custom_command import ActionCommand, CustomCommand

chat.append_custom_command(
    CustomCommand("/review", "Review $path for bugs", args=["path"]),
)

state = {"verbose": False}

def toggle_verbose(kwargs: dict[str, str], ui) -> str:
    state["verbose"] = not state["verbose"]
    return f"Verbose {'on' if state['verbose'] else 'off'}"

chat.append_custom_command(
    ActionCommand("/verbose", toggle_verbose, description="Toggle verbose mode"),
)
```

An action may also:

- **Be async.** It then runs as one of the UI's background tasks, cancelled when the session ends, and its result is shown when it finishes.
- **Reach the UI.** `ui.pending_attachments.append(...)` attaches to the next message, `ui.insert_input_text(text)` types at the cursor, `ui.submit_message_now(text)` submits a message and sends it into the running turn at once (for hands-free words, which no key stands behind), and `ui.append_to_output(text)` prints.
- **Run mid-turn**, with `can_run_while_thinking=True`. Otherwise a command waits for the model to finish.
- **Run from a trigger's line**, with `can_run_from_remote=True`: a page's text box or a script may then run it, where any other custom command arrives as a message. Say it only of a command as harmless from there as from the keyboard; dictation's on-demand command does, so a page that holds the microphone can start the recording it feeds.
- **Complete its first argument**, with `complete_arg=lambda prefix: [...]`.

A `/photo` command, simplified from the built-in one (`zrb.llm.presentation.camera.feature`):

```python
from zrb.llm.engine.agent.types import BinaryContent
from zrb.llm.presentation.camera import AutoCameraBackend
from zrb.llm.orchestration.custom_command import ActionCommand

camera = AutoCameraBackend()

async def attach_photo(kwargs, ui):
    photo = await camera.capture(kwargs.get("device") or None)
    if photo is None:
        return f"❌ Camera capture failed.\n{camera.get_failure_hint()}"
    ui.pending_attachments.append(BinaryContent(data=photo, media_type="image/jpeg"))
    return "📷 Photo attached"

chat.append_custom_command(
    ActionCommand(
        "/photo",
        attach_photo,
        args=["device"],
        complete_arg=lambda prefix: [d for d in camera.list_devices() if d.startswith(prefix)],
    )
)
```

To write your own kind, subclass `AnyCustomCommand`. Its `handle(kwargs, ui)` decides: returning `None` (the default) sends `get_prompt(kwargs)` to the LLM, and returning a string handles the command in-process and shows that string. Its `can_run_while_thinking`, `can_run_from_remote` and `get_arg_completions(prefix)` default to `False`, `False` and no completions.

A trigger yields items, and each item becomes a user turn. An item may be:

| Item | Sends |
|---|---|
| `str` | Text alone |
| `TriggerMessage(text, attachments)`, or any `(text, attachments)` two-tuple | Text with attachments. `attachments` takes what `/attach` takes: file paths or `BinaryContent` |
| `TriggerInput(text, attachments, source)` | The same, plus the turn's [input provenance](custom-ui.md#input-provenance), shown to the model in its live context |
| `TriggerReply(...)` | An answer to the pending prompt (below) |

`TriggerMessage` and `TriggerReply` are exported from `zrb`; all four come from `zrb.llm.presentation.ui`. An item with neither text nor attachments is skipped, and a malformed item is reported while the trigger carries on.

A text item that is exactly `/clear` (or `/new`) or `/plan`, or a custom command that says `can_run_from_remote` (dictation's `/voice`), with no attachments, runs as that slash command rather than going to the model, so a phone's text box or a script can start a new session or an on-demand recording. `/compress` already works from a trigger, since it is read from the turn's own text. Every other command — `/exec`, `/yolo`, `/sandbox`, `/judge`, `/load`, `/attach`, `/exit` — stays keyboard-only and arrives as an ordinary message: a remote source may not run a shell command or loosen an approval, for the same reason it may not answer one. The command's `PostCommand` hook fires as it does from the keyboard, which is how a front end learns that it ran.

```python
import asyncio
from zrb import TriggerMessage


async def inbox():
    while True:
        await asyncio.sleep(60)
        yield TriggerMessage("Summarize the new report.", ["./reports/latest.pdf"])


chat.append_trigger(inbox)
```

A trigger that speaks for the user (such as hands-free dictation) can yield `TriggerReply(text, approval=None, started_at=None)` instead, which answers the tool approval or question being asked, if there is one: a question gets `text`, an approval gets `approval` (or `text` when it is `None`). With `started_at` (`time.monotonic()` when the user began speaking), only a prompt already pending by then is answered; one that appeared later gets `text` as a turn. A plain string never answers one, so a scheduled or remote trigger cannot approve a tool call.

Camera, dictation and speech are added with one call each — see [Voice and camera](voice-and-camera.md).

### History Manager

```python
from zrb.llm.capabilities.history_manager import FileHistoryManager

chat.history_manager = FileHistoryManager(history_dir="./my-history/")
```

`history_manager` and `conversation_name` are also readable as one group via the `history_config` read-only property (a `HistoryConfig`, computed fresh on every read — never cached, so a `history_manager` reassignment is immediately visible through it):

```python
chat.history_config.history_manager
chat.history_config.conversation_name
```

Same property, same fields, on both `LLMTask` and `LLMChatTask`.

To store history somewhere else (a database, an object store), subclass `AnyHistoryManager` from `zrb.llm.capabilities.history_manager.any_history_manager`. The setter rejects anything else with a `TypeError`. It has four methods:

| Method | Called to |
|---|---|
| `load(conversation_name)` | Return the conversation's messages, or `[]` when there are none |
| `update(conversation_name, messages)` | Replace the conversation's messages in memory. Called during and after a turn |
| `save(conversation_name, write_backup=True)` | Persist what `update` staged. `write_backup` asks for a backup copy of the previous version |
| `search(keyword, include_delegated=True, include_empty=True)` | Return conversation names matching `keyword`, for `/load` completion. `include_delegated=False` omits sub-agent transcripts, `include_empty=False` omits conversations holding no messages |

### Other public members

| Member | What it is for |
|---|---|
| `prepend_ui_factory` / `remove_ui_factory` | Add a UI factory ahead of the others, or drop one |
| `prepend_approval_channel` / `remove_approval_channel` | Add an approval channel ahead of the others, or drop one |
| `uis` | The UIs attached directly (not through factories) |
| `active_hook_manager` | The `HookManager` of the run in flight, or `None` between runs |
| `run_interactive_session` / `run_non_interactive_session` | Run the chat with a UI, or one-shot. The task's action calls these; call them only from a subclass that replaces the action, and pass the arguments by keyword |
| `teardown_interactive_resources` / `teardown_background_hooks` | Release process-wide resources when an interactive chat ends; settle a run's detached (`async: true`) hooks |
| `get_ui_conversation_name(ui, initial_name)` | The conversation a UI is on now (it changes on `/load`), falling back to `initial_name` |

---

## Comparison with LLMTask

| Feature | `LLMChatTask` | `LLMTask` |
|---------|---------------|-----------|
| **Use case** | Interactive conversation | Single-shot processing |
| **Conversation history** | Persistent across turns and runs | One turn per run; history persists across runs under `conversation_name` |
| **TUI** | Full-screen terminal UI | No TUI (programmatic only) |
| **Custom commands** | Yes | No |
| **Triggers (callables returning async iterables)** | Yes | No |
| **Response handlers** | Yes | No |
| **Tool policies** | Yes | No |
| **Permission policy** | `permissions=` (arg + property) | Same |
| **Filesystem sandbox** | `sandbox=` (arg + property) | Same |
| **Shared tool APIs** | `append_tool`, `append_tool_factory`, `append_toolset` | Same |
| **Hook system** | `append_hook_factory` onto a **fresh** manager per run (the web chat keeps one manager per conversation across its messages) | `append_hook_factory` onto a **persistent** manager |
| **History processors** | `append_history_processor` | Same |
| **Stream observers** | `append_stream_observer` | Same |
| **Capability factories** | `append_capability_factory` | No (`capabilities=` only) |
| **System prompt** | Via `system_prompt` or `prompt_manager` | Same |

---

## Related

- [Programming the Agent](llm-tasks.md): when to use `LLMTask` or `LLMChatTask`, and the guide to these parameters
- [LLMTask API Reference](llm-task-reference.md): the single-shot sibling
- [Chat](chat.md): the built-in chat these options shape, and its slash commands
- [Programming the Prompt](prompts.md): `message`, `system_prompt`, `prompt_manager` and seeding a chat
- [Tools](tools.md), [Skills](skills.md) and [Sub-agents](sub-agents.md): what to add with the builder methods
- [Models](models.md): `model`, `model_settings`, `capabilities` and the model registry
- [Context and Memory](context-and-memory.md): history manager, processors and rewind
- [Hooks](hooks.md): hook factories and their isolation
- [Permission Policy](permissions.md), [Sandbox](sandbox.md) and [Customizing Tool Approval](approval.md): the approval and policy slots
- [Custom UI and Approval Channels](custom-ui.md): UIs, factories, input provenance and channels
- [Voice and Camera](voice-and-camera.md): camera, dictation and speech commands
- [LLM Component Registries](component-registries.md): the same verbs at project scope
- [Programming the voice](programming-the-voice.md): plug in your own speech backends

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > LLMChatTask API
