🔖 [Documentation Home](../README.md) > [Technical Specs](README.md) > Context Propagation

# Context Propagation (Technical Specification)

Zrb threads execution state through async coroutines with `contextvars.ContextVar` instead of explicit parameters. Every public ambient `ContextVar` is indexed in `src/zrb/contextvars.py`, split into five layers; the few private ones, which only their own module reads, are listed under [Private Variables](#private-variables). `test/architecture/test_contextvar_registry_complete.py` walks `src/zrb` for `ContextVar(` definitions and fails on one that is in neither place. Update this page whenever you add, remove, or rename one.

The design rationale is [ADR-0004](../adr/adr-0004.md), and [The System](../architecture/0-system/system.md) shows where ambient state fits. For where the agent-run variables are bound during a chat request, see the [Chat Request Tour](../architecture/chat-request-tour.md).

---

## Table of Contents

- [The Five Layers](#the-five-layers)
- [RunScope: the One Typed Carrier](#runscope-the-one-typed-carrier)
- [Private Variables](#private-variables)
- [The Scoping Pattern](#the-scoping-pattern)
- [Inheritance Pattern](#inheritance-pattern)
- [Resource Ownership and Cleanup](#resource-ownership-and-cleanup)
- [Why ContextVar (not Globals or Thread-locals)?](#why-contextvar-not-globals-or-thread-locals)
- [Known Inefficiency: env Dict Copy](#known-inefficiency-env-dict-copy)
- [Gotcha: asyncio.create_task() and Context Timing](#gotcha-asynciocreate_task-and-context-timing)
- [Gotcha: ThreadPoolExecutor Does Not Copy the Context](#gotcha-threadpoolexecutor-does-not-copy-the-context)
- [Related](#related)

---

## The Five Layers

**Layer 1 — Task execution** (`src/zrb/context/any_context.py`):

```python
current_ctx: ContextVar[AnyContext | None] = ContextVar("current_ctx", default=None)
```

The active `Context` for the executing task. Set at the start of `execute_task_action()`, reset in its `finally` block.

**Layer 2 — LLM agent execution** (`src/zrb/llm/contracts/shared/agent_state.py`). `current_run_scope` is bound at the start of `run_agent()` and reset when its scope exits; `current_answer_presenter` is bound by the UI around the turn (`presentation/ui/turn_execution.py`), because only a UI has a surface to draw on. What a run carries is one `RunScope`; see [RunScope](#runscope-the-one-typed-carrier) below. The variables that remain beside it are not fields of it:

| Variable | Type | Purpose |
|---|---|---|
| `current_run_scope` | `RunScope \| None` | The run's state as one frozen value (ui, tool confirmation, yolo, approval channel, hook manager, limiter, models, run id, parent, turn id); read via `get_current_run_scope()` and the per-field getters, changed with `override_run_scope(**fields)`. `None` when nothing is bound |
| `pending_turn_id` | `str` | A turn id minted before its run exists: a task builds its agent (and resolves the model) first, and those trace lines must carry the id the run then uses. The run takes it as its scope's `turn_id` and clears this, so a nested run started inside the turn mints its own |
| `current_hook_state_observer` | `Callable[[str, bool], None] \| None` | Told which hook holds the turn, by name, as it starts and finishes (the status-line badge). A ContextVar rather than state on the manager, because a manager can be shared by concurrent runs and would report one session's hooks to another's |
| `current_answer_presenter` | `Callable[[str], None] \| None` | Draws a turn's finished answer the moment its text exists, before the Stop hooks run, so a judge reading the turn does not hold the answer off the screen. Unset in an engine run with no surface |
| `current_shell_cut_signal` | `ShellCutSignal \| None` | The run's send-now flag (`src/zrb/llm/contracts/shared/shell_cut.py`): Ctrl+G tells the run's in-flight `Shell` call to move to the background. Per run, so one session's keypress never moves another's command; read via `get_run_shell_cut_signal()` |

What the scope's fields hold, and the getter that reads each:

| Field | Getter | Purpose |
|---|---|---|
| `ui` | `get_current_ui()` | Active UI for output and user interaction |
| `tool_confirmation` | `get_current_tool_confirmation()` | Tool approval policy |
| `yolo` | `get_current_yolo()` | Auto-approve all tool calls |
| `approval_channel` | `get_current_approval_channel()` | Remote approval handler |
| `hook_manager` | `get_current_hook_manager()` | Hook manager for the run; nested tools (e.g. delegate) fire SubagentStart/Stop on it |
| `limiter` | `get_current_llm_limiter()` | Rate/token limiter for the run; tools that call a model themselves (delegate, web/file/code analysis) reach it through `get_run_llm_limiter()` |
| `run_id` | `get_current_agent_run_scope()` | Identifies this agent run to nested tools needing per-conversation state (e.g. `file_observation.py`'s read-before-overwrite tracking) — the session name for a top-level run, a fresh per-delegation id for a sub-agent, so a sub-agent never inherits what its parent or siblings observed |
| `parent` | `is_current_run_nested()` | The run this one started inside (a sub-agent, a hook agent such as the memory reviewer, or a skill), or `None` for the user's own turn; the getter answers whether there is one, so listeners and hooks distinguish nested/background runs from the user's own turn |
| `small_model` | `get_current_small_model()` | The UI's own `small_model` (set by `/model small ...`), so the memory reviewer's model and other small-tier consumers resolve per-session instead of leaking one process-wide value across concurrent chat sessions |
| `multimodal_model` | `get_current_multimodal_model()` | The UI's own `multimodal_model` (set by `/model multimodal ...`), read by the attachment-description pipeline and the multimodal dictation backend, per-session for the same reason |
| `model` | `get_current_model()` | The run's main model, so a helper needing its own model (the summarizer, the memory reviewer) falls back to it rather than to `CFG.LLM_MODEL` |
| `turn_id` | `get_current_turn_id()` | The id of the turn this run is working on, shared by the turn's request rows, its Stop payload and its trace lines. `run_agent()` takes `pending_turn_id` if one was minted, else a fresh id. Empty when no scope is bound |

**Layer 3 — Permission state** (`src/zrb/llm/capabilities/permission/state.py`):

| Variable | Type | Purpose |
|---|---|---|
| `current_permission_policy` | `PermissionPolicy \| None` | In-force tool ruleset (`None` = legacy yolo behavior). Set by `run_agent()` from the explicit arg or inherited from a parent run; reset in its `finally` block. |
| `current_agent_mode` | `AgentModeState` | Mutable holder whose `.mode` is `AgentMode.BUILD` or `AgentMode.PLAN`. `run_agent()` binds a fresh run-local holder (`enter_agent_mode_scope`) and writes the final mode back to the caller's on exit; the mode itself is switched by the `EnterPlanMode` / `ExitPlanMode` tools and by the UI's `/plan` and Shift+Tab; `PLAN` makes `get_effective_policy()` return the read-only `PLAN_MODE_POLICY`. |

**Layer 4 — Sandbox state** (`src/zrb/llm/capabilities/sandbox/state.py`):

| Variable | Type | Purpose |
|---|---|---|
| `current_sandbox_policy` | `SandboxPolicy \| None` | In-force filesystem-containment policy (`None` = resolve from the session UI's `/sandbox` override, else `CFG.LLM_SANDBOX_*`, enabled by default unless turned off). Set by `run_agent()` from the explicit arg or inherited from a parent run (and bound around system-prompt rendering in `execute_llm_task_turn()`); reset in its `finally` block. Consumed by the `sandbox_gate` in `agent/gates.py` (which reads the policy `run_agent()` passes as `deps`, falling back to this var) and the shell tools' OS-sandbox wrapper. |

**Layer 5 — Tool ambient state** (`src/zrb/llm/contracts/shared/ambient_state.py`). Set at several points rather than a single entry point — the worktree tools (`src/zrb/llm/capabilities/tool/delegate/worktree.py`), the per-turn live-context wiring (`src/zrb/llm/capabilities/prompt/live_context/context.py`, which sets the session name and interactive mode), and the chat session runner:

| Variable | Type | Purpose |
|---|---|---|
| `active_worktree` | `str` | Path of the worktree the agent is operating in (set by `EnterWorktree`, cleared by `ExitWorktree`) |
| `_current_session` | `str` | The active conversation's *display* session name, defaulted by tools (todo tools, `DelegateToAgent`, `BufferedUI`) called without an explicit `session=` — a client-supplied label with no uniqueness guarantee, never a resource-ownership key |
| `interactive_mode` | `bool` | Whether the chat session is interactive — gates `ask_user_question` so non-interactive runs short-circuit instead of blocking on stdin |
| `input_provenance` | `InputProvenance \| None` | Source and transcription reliability of the current user turn, rendered in live context |
| `current_speech_voice` | `str` | The voice the utterance being made should use, bound by `Speaker`'s worker thread around each one, so a backend wrapped by another (zrb-face's) still sees it. Empty: the configured voice |
| `current_reply_emotion` | `str` | The emotion the model's reply opens with. The emotion feature's capability sets it in the run's context as it takes the emoji out of the reply, so speech picks the voice and hooks read it without the emoji ever reaching the user. Empty: none |
| `current_chat_session_id` | `str` | `ChatSessionManager`'s own unique session_id, bound once per message drive in `chat_session_runner.py`. Unlike `_current_session`, it is unique: `shell_background.py` tags background processes with it so `ChatSessionManager.remove_session()` cleans up exactly that session's processes, never a same-named one's |

## RunScope: the One Typed Carrier

A run's per-run state is one frozen dataclass, `RunScope`. It holds the UI, confirmation, approval, hook, limiter and model state, and the run's place in the tree of runs, so "nested" is read from `parent`, not inferred:

```python
@dataclass(frozen=True, eq=False)
class RunScope:
    ui; tool_confirmation; yolo; approval_channel; hook_manager; limiter
    model; small_model; multimodal_model
    run_id: str
    parent: RunScope | None      # the run this one started inside
    turn_id: str
    # is_nested == (parent is not None)
```

`_bind_run_context` builds it and binds `current_run_scope`, with `parent` the enclosing run's scope, so a sub-agent chains to its delegator, and that one to its own. A run marked `nested` with no run bound (a live sub-agent's continuation after its delegator ended) takes `UNBOUND_PARENT_RUN` as its parent, so `nested` still reads as "has a parent". A run explicitly marked top-level has none, even inside another run. Permission, sandbox and agent mode are not in it: they change mid-run (`gates.py`), so they stay ambient.

**The scope is the only carrier.** There is no per-field variable for the UI, confirmation, yolo flag, approval channel, hook manager, limiter, models, run id, nesting or turn id: each is a field of the scope, read through a typed getter.

- The typed getters (`get_current_ui`, `get_current_yolo`, `get_current_turn_id`, `get_run_hook_manager`, `get_run_llm_limiter`, the model getters, `get_current_agent_run_scope`, `is_current_run_nested`, ...) read the scope and answer the field's default when none is bound. `resolve_context_dependencies`, `TurnCursor` and the turn trace read through them like any other caller.
- `override_run_scope(**fields)` binds a copy of the current scope with those fields changed, for the `with` block. It is the one way to change what the getters answer, inside a run (the hook executor hiding the UI, tool confirmation and approval channel from a hook, a hook's agent marking itself nested, a sub-agent resuming under `AuthoritySnapshot`'s captured handler and channel, `session_model_scope`) and outside one. Outside a run it copies `UNBOUND_PARENT_RUN`, a scope of defaults, so a field nobody set reads as its default there too; a task naming its turn's id before the run exists and the idle-compaction model scope do this. A scope bound outside a run has an empty `run_id` and no parent, so a run started inside it is still top-level unless marked nested.
- `AuthoritySnapshot` is not derived from the scope: half of it is policy, which is not in the scope, and `yolo` may be an explicit override. It captures through the getters, so what it holds agrees with the scope.
- `test/architecture/test_run_scope_is_the_only_carrier.py` fails if a per-field variable for scope state is defined, imported, exported or named anywhere under `src/zrb`.

**For an embedder.** Read a field through its getter and bind a change with `override_run_scope`. `current_run_scope` and every getter are exported from `zrb.contextvars`; the `zrb.plugin` surface reaches them the same way.

`test/llm/engine/agent/run/test_run_scope.py` holds the agreement: every getter and the scope agree in a top-level run, a nested run, an `AuthoritySnapshot` rebind, a narrowed hook scope and a scope bound outside a run.

## Private Variables

Seven `ContextVar`s are not in the registry, because only their own module reads or binds them and exporting one would widen the surface an embedder may rely on. Each is reached through that module's accessors, and each is named with its reason in `PRIVATE` in `test_contextvar_registry_complete.py`:

| Variable | Module | Purpose |
|---|---|---|
| `_current_session` | `llm/contracts/shared/ambient_state.py` | The display session name (see Layer 5); exported through `get_current_context_session` / `set_current_session` |
| `_capabilities` | `llm/engine/agent/run/tool_capabilities.py` | The run's tool-name to `Capability` map, replaced each round by `register_tool_capabilities()` and read by the deferred-call cascade through `get_tool_capability()` |
| `_active_hook_scopes` | `llm/capabilities/hook/manager/execution.py` | The run scopes currently inside a hook chain, so only the outermost chain reports a hook's name to the observer: an inner chain (an agent hook's own tool call) finishing must not clear the name of the hook still holding the turn |
| `_own_background_handles` | `llm/capabilities/tool/delegate/background.py` | The handles of this session's own background delegations, for the live-context notice; `register_background_handle()` / `get_own_background_handles()` |
| `_current_component` | `llm/contracts/shared/usage_log/context.py` | The usage line's component tag, bound by `usage_component()` |
| `_current_caller` | `llm/contracts/shared/usage_log/context.py` | The usage line's caller tag, bound by `usage_caller()` |
| `_current_conversation_wiring` | `llm/orchestration/task/chat/conversation_wiring.py` | The web conversation a shared `LLMChatTask` runs for (history store, UI factory, approval channel, hook manager), bound by `conversation_wiring_scope()` around one message and read through `get_conversation_wiring()` |
| `_pinned_shell_containment` | `llm/capabilities/sandbox/os_sandbox.py` | The conversation's Turn-1 pinned containment state, bound by `pinned_shell_containment()` around prompt rendering so the system prompt prefix stays byte-identical across turns |

## The Scoping Pattern

Every `ContextVar` follows the same RAII-style pattern:

```python
token = current_ctx.set(ctx)
try:
    ...task body...
finally:
    current_ctx.reset(token)  # restores the previous value
```

`reset(token)` restores the value from before `set()`, so nested calls (e.g. a sub-agent delegated from a parent) each get their own scope while inheriting the parent's values at entry. `scoped(var, value)` in `src/zrb/util/contextvar_scope.py` is that pair as a `with` block, and the way to write it in new code.

A bare `var.set(value)` discards the token, so nothing restores it and the value outlives the block that meant it. `test/architecture/test_contextvar_writes_are_scoped.py` is a ratchet on those: every existing one is named in `UNSCOPED` with the reason its lifetime is owned from above (a worktree that lasts until `ExitWorktree`, a session name set once per turn, a wrapper in `ambient_state.py`). The list only shrinks; a new bare write is rewritten with `scoped()`, not added to it.

## Inheritance Pattern

Agent context variables fall back to the ambient value, so a child agent without an explicit argument inherits its parent's — this is how YOLO mode, approval channels, and UI handles flow through nested agent calls:

```python
# agent/run/setup.py::resolve_context_dependencies — resolve effective value
ui_arg = ui if ui is not None else get_current_ui()
effective_yolo = yolo if yolo is not None else get_current_yolo()
```

A delayed live-sub-agent continuation starts *after* the original run's scope has ended. `AuthoritySnapshot` captures the original run's effective permission, sandbox, YOLO and hook authority, and its approval handler and channel, while the scope is still active, and the continuation explicitly rebinds it, so a later, unrelated ambient context cannot broaden the continuation's authority.

## Resource Ownership and Cleanup

Tie each resource to the narrowest lifetime that can safely clean it up:

| Resource | Owner | Cleanup boundary |
|---|---|---|
| Chat driver task | `ChatSession` | Cancellation or chat-session removal |
| Background shell process | Chat session ID | Session removal or process shutdown |
| Live sub-agent session | Parent chat session ID | Agent completion or session removal |
| Activity-panel entry | Parent chat session ID | Sub-agent completion or session removal |
| Approval wait/future | Approval channel / chat session | Response, cancellation, or session removal |
| Agent run ContextVars | Agent run | `run_agent()` scope exit |
| Conversation history | Display conversation name | History manager persistence/retention |

Client-supplied display names are fine for labels and history files, never for ownership or cleanup keys. A resource that outlives one message must be owned by an opaque, stable identifier that cannot collide with another concurrent session.

## Why ContextVar (not Globals or Thread-locals)?

Zrb is fully asyncio-based, and thread-locals don't work with coroutines (many share a thread). A global dict keyed on task/session ID would work but needs lookups and manual lifecycle management. `ContextVar` integrates with the asyncio scheduler:

- `asyncio.create_task()` automatically copies the current context to the new task (PEP 567).
- `asyncio.gather()` wraps each coroutine in a task, so each one starts with a copy of the caller's context; a `ContextVar` set inside one does not reach the caller or its siblings.
- Token-based `reset()` ensures correct cleanup even if exceptions occur.

## Known Inefficiency: `env` Dict Copy

Every task `Context` (`context/context.py`, in `__init__`) copies the whole shared env dictionary:

```python
self._env = shared_ctx.env.copy()
```

This is O(n) in env vars, once per task execution — not a bottleneck for typical workloads (< 100 vars, dozens of tasks). Under memory pressure from large fan-out (hundreds of concurrent tasks, large envs), look here first; a lazy/copy-on-write approach would remove the redundant copies.

## Gotcha: `asyncio.create_task()` and Context Timing

`task/base/execution.py` (`execute_action_until_ready`) creates a new asyncio task for action execution:

```python
action_coro = asyncio.create_task(run_async(self.execute_action_with_retry(session)))
```

Python copies the context at `create_task()` time, so if the parent resets `current_ctx` before the task is scheduled, the task still sees the creation-time value. This is safe because the task is created inside `execute_task_action()`'s `current_ctx` scope, so the copied value is the right `Context`; `execute_action_with_retry` does not set `current_ctx` itself — keep this in mind if the execution model changes.

## Gotcha: `ThreadPoolExecutor` Does Not Copy the Context

A pool thread starts with an **empty** context — nothing ambient reaches work submitted to one, which silently turns every per-run value into its static default. `ThreadPoolHookExecutor` (the synchronous hook dispatcher) hit this: a hook's reviewer resolved `CFG.LLM_MODEL` instead of the run's model, since `current_model` was unset in the thread. Anything crossing a thread boundary must copy the caller's context explicitly:

```python
executor.submit(contextvars.copy_context().run, callable, *args)
```

`contextvars.copy_context()` captures the values as they are at submission; the hook's own `current_*` writes stay inside the copy, so the pool thread never mutates the caller's scope. Prefer `asyncio.to_thread`, which copies the context for you, where the call site can be async.

Copy what is safe to use from the other thread, not everything. The hook executor runs each **command** hook in an event loop of its own, so it clears the scope's `ui`, `tool_confirmation` and `approval_channel`, on it and on every parent scope (`without_caller_authority`), in the copy (`_copy_context_for_hook`): all three are driven from the caller's loop, and a hook tool reaching one would cross threads.

An **agent** hook is the exception, and it runs on the caller's loop (`ThreadPoolHookExecutor.run_inline`). It is a model call, and the run's model carries an HTTP client whose connections belong to the loop that opened them — the run's own. pydantic-ai keeps such a client while its loop still runs, which it is while a `Stop` hook is dispatched, so a judge on a pool thread sent its first request over another loop's socket and died with `<asyncio.locks.Event ...> is bound to a different event loop`; the gate logged it as "not blocking" and the turn ended unjudged. Nothing on that path blocks, so the pool bought it nothing: `wait_for` supplies the same timeout, and the three values above are bound to `None` for the length of the call instead of cleared from a copy. Rebuilding the model on the hook's loop is not an alternative — a name, a key and a base URL do not make an equivalent provider, which is what an Azure endpoint and its API version show.

## Related

- [The System](../architecture/0-system/system.md): where ambient state sits among the parts
- [Sub-agents](../architecture/2-extension-surface/sub-agents.md): how a delegated run inherits authority
- [Chat Request Tour](../architecture/chat-request-tour.md): where each variable is bound in one request
- [ADR-0004](../adr/adr-0004.md): why ambient state travels in `ContextVar`s
- [Which pattern do I reach for?](../contributing/which-pattern.md): adding a new ambient variable
- [Bootstrap](../architecture/0-system/bootstrap.md): what is registered at import
- [Maintainer Guide](../contributing/maintainer-guide.md): process-wide test state, including `ContextVar`s
- [Context and XCom](../tasks/context-and-xcom.md): read inputs and pass values between tasks

---

🔖 [Documentation Home](../README.md) > [Technical Specs](README.md) > Context Propagation
