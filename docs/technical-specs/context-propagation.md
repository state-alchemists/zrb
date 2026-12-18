🔖 [Documentation Home](../README.md) > [Technical Specs](README.md) > Context Propagation

# Context Propagation (Technical Specification)

Zrb threads execution state through async coroutines with `contextvars.ContextVar` instead of explicit parameters. Every ambient `ContextVar` is indexed in `src/zrb/contextvars.py`, split into five layers. Update this page whenever you add, remove, or rename one.

For the design rationale in brief, see [Implicit State via ContextVars](../contributing/architecture.md#implicit-state-via-contextvars); for where the agent-run variables are bound during a chat request, see [LLM Chat Request Lifecycle](../llm/llm-chat-lifecycle.md).

---

## Table of Contents

- [The Five Layers](#the-five-layers)
- [The Scoping Pattern](#the-scoping-pattern)
- [Inheritance Pattern](#inheritance-pattern)
- [Resource Ownership and Cleanup](#resource-ownership-and-cleanup)
- [Why ContextVar (not Globals or Thread-locals)?](#why-contextvar-not-globals-or-thread-locals)
- [Known Inefficiency: env Dict Copy](#known-inefficiency-env-dict-copy)
- [Gotcha: asyncio.create_task() and Context Timing](#gotcha-asynciocreate_task-and-context-timing)
- [Gotcha: ThreadPoolExecutor Does Not Copy the Context](#gotcha-threadpoolexecutor-does-not-copy-the-context)

---

## The Five Layers

**Layer 1 — Task execution** (`src/zrb/context/any_context.py`):

```python
current_ctx: ContextVar[AnyContext | None] = ContextVar("current_ctx", default=None)
```

The active `Context` for the executing task. Set at the start of `execute_task_action()`, reset in its `finally` block.

**Layer 2 — LLM agent execution** (`src/zrb/llm/contracts/shared/agent_state.py`). All eleven are set at the start of `run_agent()` and reset in its `finally` block:

| Variable | Type | Purpose |
|---|---|---|
| `current_ui` | `AnyUI \| None` | Active UI for output and user interaction |
| `current_tool_confirmation` | `AnyToolConfirmation` | Tool approval policy |
| `current_yolo` | `bool` | Auto-approve all tool calls |
| `current_approval_channel` | `AnyApprovalChannel \| None` | Remote approval handler |
| `current_hook_manager` | `HookManager \| None` | Hook manager for the run; nested tools (e.g. delegate) fire SubagentStart/Stop on it |
| `current_llm_limiter` | `LLMLimiter \| None` | Rate/token limiter for the run; tools that call a model themselves (delegate, web/file/code analysis) reach it through `get_run_llm_limiter()` |
| `current_agent_run_scope` | `str` | Identifies this agent run to nested tools needing per-conversation state (e.g. `file_observation.py`'s read-before-overwrite tracking) — the session name for a top-level run, a fresh per-delegation id for a sub-agent, so a sub-agent never inherits what its parent or siblings observed |
| `current_nested_run` | `bool` | Whether this run was started from inside another one (a sub-agent, a hook agent such as the memory reviewer, or a skill); read via `is_current_run_nested()` so listeners and hooks distinguish nested/background runs from the user's own turn |
| `current_small_model` | `str \| Model \| None` | The UI's own `small_model` (set by `/model small ...`), so the memory reviewer's model and other small-tier consumers resolve per-session instead of leaking one process-wide value across concurrent chat sessions |
| `current_multimodal_model` | `str \| Model \| None` | The UI's own `multimodal_model` (set by `/model multimodal ...`), read by the attachment-description pipeline and the multimodal dictation backend, per-session for the same reason |
| `current_model` | `str \| Model \| None` | The run's main model, so a helper needing its own model (the summarizer, the memory reviewer) falls back to it rather than to `CFG.LLM_MODEL` |

**Layer 3 — Permission state** (`src/zrb/llm/capabilities/permission/state.py`):

| Variable | Type | Purpose |
|---|---|---|
| `current_permission_policy` | `PermissionPolicy \| None` | In-force tool ruleset (`None` = legacy yolo behavior). Set by `run_agent()` from the explicit arg or inherited from a parent run; reset in its `finally` block. |
| `current_agent_mode` | `AgentModeState` | Mutable holder whose `.mode` is `AgentMode.BUILD` or `AgentMode.PLAN`. `run_agent()` binds a fresh run-local holder (`enter_agent_mode_scope`) and writes the final mode back to the caller's on exit; the mode itself is switched by the `EnterPlanMode` / `ExitPlanMode` tools and by the UI's `/plan` and Shift+Tab; `PLAN` makes `get_effective_policy()` return the read-only `PLAN_MODE_POLICY`. |

**Layer 4 — Sandbox state** (`src/zrb/llm/capabilities/sandbox/state.py`):

| Variable | Type | Purpose |
|---|---|---|
| `current_sandbox_policy` | `SandboxPolicy \| None` | In-force filesystem-containment policy (`None` = resolve from `CFG.LLM_SANDBOX_*`, disabled unless the deployment opted in). Set by `run_agent()` from the explicit arg or inherited from a parent run; reset in its `finally` block. Consumed by the `sandbox_gate` in `agent/gates.py` (which reads the policy `run_agent()` passes as `deps`, falling back to this var) and the shell tools' OS-sandbox wrapper. |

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

## The Scoping Pattern

Every `ContextVar` follows the same RAII-style pattern:

```python
token = current_ctx.set(ctx)
try:
    ...task body...
finally:
    current_ctx.reset(token)  # restores the previous value
```

`reset(token)` restores the value from before `set()`, so nested calls (e.g. a sub-agent delegated from a parent) each get their own scope while inheriting the parent's values at entry.

## Inheritance Pattern

Agent context variables fall back to the ambient value, so a child agent without an explicit argument inherits its parent's — this is how YOLO mode, approval channels, and UI handles flow through nested agent calls:

```python
# agent/run/setup.py::resolve_context_dependencies — resolve effective value
ui_arg = ui if ui is not None else current_ui.get()
effective_yolo = yolo if yolo is not None else current_yolo.get()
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

Copy what is safe to use from the other thread, not everything. The hook executor runs each **command** hook in an event loop of its own, so it clears `current_ui`, `current_tool_confirmation` and `current_approval_channel` in the copy (`_copy_context_for_hook`): all three are driven from the caller's loop, and a hook tool reaching one would cross threads.

An **agent** hook is the exception, and it runs on the caller's loop (`ThreadPoolHookExecutor.run_inline`). It is a model call, and the run's model carries an HTTP client whose connections belong to the loop that opened them — the run's own. pydantic-ai keeps such a client while its loop still runs, which it is while a `Stop` hook is dispatched, so a judge on a pool thread sent its first request over another loop's socket and died with `<asyncio.locks.Event ...> is bound to a different event loop`; the gate logged it as "not blocking" and the turn ended unjudged. Nothing on that path blocks, so the pool bought it nothing: `wait_for` supplies the same timeout, and the three values above are bound to `None` for the length of the call instead of cleared from a copy. Rebuilding the model on the hook's loop is not an alternative — a name, a key and a base URL do not make an equivalent provider, which is what an Azure endpoint and its API version show.

---

🔖 [Documentation Home](../README.md) > [Technical Specs](README.md) > Context Propagation
