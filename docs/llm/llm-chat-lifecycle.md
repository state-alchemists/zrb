🔖 [Documentation Home](../README.md) > [LLM](./) > LLM Chat Request Lifecycle

> **Contributor page.** This is a code tour for people changing zrb itself: it names source files and internal classes, which change between releases. To *use* or *program* the agent, start at [the LLM docs index](./README.md). For the design behind each stage, see [Architecture](../architecture/README.md).

# Anatomy of a `zrb llm chat` Request

You typed `zrb llm chat "summarise this repo"`. What just happened?

This page traces a single request top-to-bottom — every file the request lands in, in order. Use it as a navigation map: when you need to debug or extend a stage, the file path under each step is where to start reading. Existing docs go deeper at each layer; this page only stitches them together.

---

## Table of Contents

- [Stage 1 — CLI bootstrap](#stage-1--cli-bootstrap)
- [Stage 2 — Task resolution & invocation](#stage-2--task-resolution--invocation)
- [Stage 3 — `LLMChatTask` build & UI selection](#stage-3--llmchattask-build--ui-selection)
- [Stage 4 — Inner `LLMTask` & agent run](#stage-4--inner-llmtask--agent-run)
- [Stage 5 — `run_agent` execution loop](#stage-5--run_agent-execution-loop)
- [Stage 6 — UI streaming, hooks, approvals](#stage-6--ui-streaming-hooks-approvals)
- [Stage 7 — History persistence & shutdown](#stage-7--history-persistence--shutdown)
- [Cheat sheet: who owns what](#cheat-sheet-who-owns-what)

---

## Stage 1 — CLI bootstrap

```mermaid
flowchart TD
    Cmd(["zrb llm chat 'summarise this repo'"]) --> Serve["src/zrb/__main__.py :: serve_cli()"]
    Serve --> Run["src/zrb/runner/cli.py :: cli.run(argv)"]
```

`serve_cli()` configures the root logger, loads any `ZRB_INIT_MODULES` / `ZRB_INIT_SCRIPTS`, then loads every `zrb_init.py` found between the filesystem root and `cwd`, outermost first (this is how task definitions in parent directories become available — see [tasks-and-lifecycle.md](../core-concepts/tasks-and-lifecycle.md#the-zrb_initpy-file)). It then calls `cli.run(sys.argv[1:])`.

`cli` (`src/zrb/runner/cli.py`) is an `AnyGroup` populated at import time with the built-in `llm chat` task plus anything user `zrb_init.py` files registered.

---

## Stage 2 — Task resolution & invocation

```mermaid
flowchart TD
    Run["src/zrb/runner/cli.py :: Cli.run()"] --> Extract["src/zrb/group/group.py :: Group.extract_node()"]
    Extract -->|"walks argv to a task"| Task["src/zrb/builtin/llm/chat.py :: llm_chat"]
    Task -->|the resolved task| Lifecycle["src/zrb/task/base/lifecycle.py :: run_task_async()"]
```

`Group.extract_node(["llm", "chat", "summarise this repo"])` returns the `llm_chat` task plus residual args. `Cli._run_task()` builds a `Session` + `SharedContext` and calls `task.run()`, which reaches `run_task_async()` and enters the standard task execution lifecycle (the 5-step flow described in [architecture.md](../contributing/architecture.md#the-task-execution-lifecycle)).

For non-LLM tasks, the lifecycle ends here. For an `LLMChatTask`, the action handler delegates into the chat machinery.

---

## Stage 3 — `LLMChatTask` build & UI selection

```mermaid
flowchart TD
    Exec["src/zrb/llm/orchestration/task/chat/execution.py :: ChatExecution.exec_action()"]
    Exec -->|builds the inner LLMTask inline| Build["inner LLMTask — tools, toolsets, system prompt, capabilities"]
    Exec -->|resolves| Running["src/zrb/llm/orchestration/task/chat/running.py → src/zrb/llm/presentation/ui/session.py — resolve UIs, triggers, commands"]
```

`LLMChatTask` (`src/zrb/llm/orchestration/task/chat/task.py`) is a plain `BaseTask` subclass that composes its behavior as parts: `ChatExecution` (`execution.py`) owns `exec_action`, `ChatRunning` (`running.py`) resolves triggers and commands and hands an interactive run to `run_interactive_session` (`ui/session.py`). They are **composed attributes** (`self._execution`, `self._running`), not base classes.

Three things happen here:

1. **Build the inner `LLMTask`** with the resolved tools, toolsets, system prompt, capabilities, and history processors (inside `ChatExecution.exec_action`). Heavy collaborator: `zrb.llm.capabilities.prompt.manager.PromptManager` assembles the system prompt; `zrb.llm.capabilities.skill.SkillManager`, `zrb.llm.capabilities.hook.HookManager`, and `zrb.llm.orchestration.subagent.sub_agent_manager` contribute their respective pieces.
2. **Resolve UIs** from `ui_factories` (or fall back to the default TUI). For `zrb llm chat`, this ends up being the prompt-toolkit UI in `src/zrb/llm/presentation/ui/default/ui.py`. See [llm-custom-ui.md](./llm-custom-ui.md) for the UI factory contract.
3. **Wrap approval channels** — if multiple are present, in a `MultiplexApprovalChannel`. Otherwise the single channel passes through.

The chat task then calls into the inner `LLMTask` execution path.

---

## Stage 4 — Inner `LLMTask` & agent run

```mermaid
flowchart TD
    Inner["src/zrb/llm/orchestration/task/llm_task.py :: LLMTask._exec_action()"] --> Create["src/zrb/llm/engine/agent/common.py :: create_agent()"]
    Create -->|"builds a pydantic_ai.Agent"| RunAgent["src/zrb/llm/engine/agent/run/runner.py :: run_agent()"]
```

`LLMTask._exec_action()` resolves dynamic attributes (model, system prompt, message), calls `create_agent()` to build a `pydantic_ai.Agent`, then enters `run_agent()`.

`run_agent()` is where the per-run state gets bound: one `RunScope` as `current_run_scope` (the UI, tool confirmation, YOLO flag, approval channel, hook manager, limiter, models, run id, parent run and turn id, read through `get_current_ui()`, `get_current_yolo()` and the other typed getters), plus the `current_permission_policy` and `current_sandbox_policy` variables. They're bound on an `ExitStack` and reset when the run ends. The agent mode gets its own per-run scope (`enter_agent_mode_scope()`), so concurrent runs don't share plan/build state; the plan-mode tools switch it within that scope. See [Context Propagation](../technical-specs/context-propagation.md) for the full ContextVar map.

---

## Stage 5 — `run_agent` execution loop

```mermaid
flowchart TD
    Loop["src/zrb/llm/engine/agent/run/execution.py :: _execution_loop()"] --> Sanitize["sanitize_history() — history_utils.py"]
    Sanitize --> Stream["agent.run(event_stream_handler=...) — pydantic_ai"]
    Stream --> Collect["collect events and tool calls"]
    Collect -->|exception| Retry["retry_loop.py — retry, strip thinking, or give up"]
    Collect -->|"result.output / result.all_messages()"| Post["sanitize_history(result) — history_utils.py"]
    Retry --> Sanitize
    Post -->|"deferred tool approvals, empty completion, Stop-hook continuation"| Sanitize
```

This is the heart. Every round of the loop:

1. **Sanitize history** before the model call. Three steps in fixed order (`_SANITIZE_STEPS`): `filter_nil_content` → `sanitize_orphaned_tool_calls` → `ensure_alternating_roles`; the first two also drop messages left with no parts, so there is no separate empty-message pass. Why each step exists, and which providers' bugs each one neutralises, is documented in [LLM History Sanitization](../technical-specs/llm-history-sanitization.md).
2. **Stream events** from `pydantic_ai` via the `event_stream_handler` passed to `agent.run()` — the handler registers the live `RunContext` on the UI. Before each model request is built, the `DeliverQueuedMessages` capability (`queue_checkpoint.py`, from its `process_history` hook, which pydantic-ai drains into the same request) asks the UI to hand the ready queued messages to this same run, which is how a message typed mid-turn is read inside it instead of after it: the entry being edited and any inside its one-second grace stay in the queue, and `Ctrl+G` sends everything now (ADR-0076). `result_output`/`run_history` come from `agent.run()`'s direct return value, not a stream-witnessed event; `_execution_loop` re-fires a synthetic `AgentRunResultEvent` through the per-event handler afterward so usage accounting keeps working. The OpenAI client also gets a runtime monkey-patch from `openai_patch.py` so it never serialises `"content": null` when there are tool calls.
3. **Classify exceptions** (`error_classifier.py`) and decide whether to retry, strip thinking parts, or give up (`retry_loop.py`).
4. **Sanitize the result history** after a successful turn so the next call sees a provider-clean message list.

Compression runs *before* the loop starts inside `run_agent()` → `_prepare_history()`, which fires `PreCompact`, runs the agent's history processors, and then fires `PostCompact`.

The summarizer processor (`create_summarizer_history_processor()` in `src/zrb/llm/engine/summarizer/history_summarizer/summary_processor.py`) performs both tiers in one pass:

- **Tier 1 (message pruning):** Oversized tool results are replaced in place by their head and tail plus a pointer to their verbatim file; no model is asked.
- **Tier 2 (conversational compaction):** Triggers when tokens exceed `LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD` (default `min(200_000, 75% of the model's prompt budget)`) or messages exceed `LLM_HISTORY_SUMMARIZATION_WINDOW`. It keeps the newest turns fitting the tail budget (`LLM_HISTORY_TAIL_BUDGET_RATIO`, capped by `LLM_HISTORY_TAIL_MAX_TOKENS`), archives replaced messages word-for-word to `<LLM_HISTORY_DIR>/verbatim/<session>.md` (omitting the pointer rather than failing if the write fails), drops orphaned tool returns, and re-alternates roles. Any orphaned tool *call* left in the kept slice is scrubbed on the next sanitize pass.

---

## Stage 6 — UI streaming, hooks, approvals

While the agent streams events, three side channels are active:

```mermaid
flowchart LR
    Events([agent events]) --> Stream["stream_response.create_event_handler()"]
    Events --> Hooks["HookManager.execute_hooks(PRE_TOOL_USE / POST_TOOL_USE, …)"]
    Events --> Tool{"tool call?"}
    Stream --> Out["UI.append_to_output()"]
    Hooks --> Side["hook side-effects"]
    Tool -->|approval| Handler["tool_call_handler → UI.ask_user() / approval channel"]
    Tool -->|execution| Exec["pydantic_ai runs the tool → ToolReturnPart back to history"]
```

Tool approval flow (the cascade in `agent/run/deferred_calls_cascade.py::resolve_approval`; the first stage with a verdict wins):
- If the tool is intrinsically interactive (e.g. `AskUserQuestion`, registered via `register_always_auto_approve`), it is auto-approved first — a separate prompt would render before the question itself.
- Tool policies (e.g. `auto_approve(...)`, the shell-safety policy) and then the permission policy may approve or deny.
- If the permission policy had no rule for the call, a tool the harness approves by default (the memory verbs, `ReadToolResult`, the sub-agent messages, `EnterWorktree` — `register_default_auto_approve`, populated by `apply_common_tools`) runs here. A rule that says `ask` or `deny` was already final above, so this only removes prompts nobody asked for.
- If neither decided and the run's YOLO flag (`get_current_yolo()`) is `True` (or the tool is in the selective YOLO set), the tool runs.
- A `PermissionRequest` hook may decide next.
- When the approval channel or the terminal prompt produces an answer, the observe-only `PermissionResolved` hook fires.
- Otherwise the call goes to the run's approval channel (`get_current_approval_channel()`) if one is set, else to its tool confirmation (`get_current_tool_confirmation()`, the terminal prompt). For HTTP chat, `MultiplexApprovalChannel` lets the SSE backend handle the prompt. A call that neither mechanism answers is denied rather than left unresolved: every deferred approval carries a real verdict, because `DeferredToolResults` accepts only `bool`, `ToolApproved`, or `ToolDenied`.

UI streaming uses `prompt_toolkit` for the default TUI; HTTP chat uses SSE. Both implement the same `AnyUI`. See `src/zrb/llm/presentation/ui/any_ui/__init__.py` for the contract (`base/ui.py` is the shared base class); [llm-custom-ui.md](./llm-custom-ui.md) for authoring.

Hook events fire at well-defined points (USER_PROMPT_SUBMIT, PRE_TOOL_USE, POST_TOOL_USE, POST_TOOL_USE_FAILURE, PERMISSION_REQUEST, PERMISSION_RESOLVED, NOTIFICATION, SESSION_START, SESSION_END, …). See [hooks.md](./hooks.md) for the full event list and authoring patterns.

### Tracing an AGENT-type hook (the memory reviewer)

The built-in memory reviewer (`llm/capabilities/hook/builtin/memory_reviewer.py`, see [hooks.md](./hooks.md#the-memory-reviewer)) is the one hook type whose builder can't live in `hook/execution/creator.py` next to the command/prompt builders — building an agent means importing the agent subsystem, which already depends on `hook.manager` to fire `PreToolUse`/`PostToolUse`, so a direct import back would recreate that cycle. If it misbehaves, the real call path crosses that seam:

1. `memory_reviewer.py::register_memory_reviewer_hook` — a hook factory, seeded into every fresh `HookManager`'s `_hook_factories` (`hook/manager/manager.py.__init__`). It registers three hooks: `memory-event-log` and `memory-interrupt-log` whenever `LLM_MEMORY_ENABLED` is on, each through `register_hook_config` and then swapped by `_register_log_hook` for a callable that writes the line and builds no agent (the registry does not refuse a duplicate, so `_register_log_hook` checks the name itself — a re-scan of a live manager would otherwise add a second copy); and `memory-reviewer` itself, on the `memory_reviewer` system prompt with `SearchMemory`/`Remember`/`Forget`/`Read`, when `LLM_MEMORY_REVIEWER_ENABLED` is on as well. With `LLM_MEMORY_REVIEWER_BATCH_TURNS` above 1 the registered reviewer is wrapped by `memory_review_batch.py::ReviewBatch.collect_turn`, which queues each turn on disk (`memory_review_queue.py`) until the batch is full and then calls the registered reviewer with one payload carrying every held turn (`turns`), and a fourth hook, `memory-review-flush` (registered whatever the batch size), calls `ReviewBatch.flush_pending` on `PostCompact`, `Idle` and `SessionEnd`. `ChatRunning.run_interactive_session` (`orchestration/task/chat/running.py`) calls `replay_memory_reviews` on the session's manager before the UI starts, which runs `ReviewBatch.replay_pending` over every queue an ended conversation left. With 1 the reviewer is not wrapped and steps 2–6 are unchanged; the flush hook is still registered, so a queue a larger batch left on disk is drained.
2. `agent/run/runner.py` fires `HookEvent.STOP`, computing `wrote_files`, `changed_paths` (via `hook/turn_evidence.py`) and `memory_due` — true on every completed turn while `LLM_MEMORY_ENABLED` is on, whether or not the reviewer is, because the log hooks match it and the reviewer's own switch decides whether it joins them. The payload also carries `last_request`: the turn's last request as it went on the wire, with its answer, recorded by `RecordRequest` on every `agent.run` the loop makes (`agent/run/execution.py::_do_agent_run`), for a hook that forks it to read the turn from the provider's cache ([ADR-0042](../adr/adr-0042.md)).
3. `hook/manager/manager.py::_select_inner_hook`, for `HookType.AGENT`, calls `get_agent_hook_builder()` (`hook/agent_hook_registry.py`) instead of importing the agent package directly — that's the circular-dependency seam.
4. `agent/__init__.py` imports `agent/hook_agent.py` from its PEP 562 `__getattr__`, so the `register_agent_hook_builder(create_agent_hook)` call fires the first time anything resolves `create_agent`, `run_agent`, `AnyToolConfirmation` or `create_summarizer_agent`. This is *why* the registry already has a builder by the time step 3 runs in any real process (every entry point resolves one of those names while building its agent, before a hook manager ever scans).
5. `agent/hook_agent.py::create_agent_hook` resolves `tools` through `resolve_agent_hook_tools` — the memory tools live behind factories rather than the static registry — and calls `run_llm_hook` (`hook/execution/creator.py`), the actual LLM round-trip.
6. Back in `hook/manager/manager.py`: matcher evaluation (`matcher.py`), priority sort, and — since the reviewer is `async: true` — fire-and-forget dispatch and drain/timeout handling on shutdown.

A hook-only test that never imports `zrb.llm.engine.agent` sees `get_agent_hook_builder()` return `None` at step 3 and gets a logged "agent hooks unavailable" placeholder instead — expected, not a bug.

---

## Stage 7 — History persistence & shutdown

```mermaid
flowchart LR
    Save["src/zrb/llm/capabilities/history_manager/file_history_manager/manager.py :: save()"]
    Save -->|default path| File["~/.zrb/llm-history/&lt;session_name&gt;.json"]
```

Persistence happens per turn, not only at exit:
- If rewind is enabled, the UI takes a `SnapshotManager` filesystem snapshot *before* each turn (`ui/turn_snapshot.py`).
- During a turn, `LLMTask` checkpoints the history (without a backup) at each tool-call round trip; after the turn it saves the final history, with a timestamped backup, through the active `HistoryManager` (default directory: `LLM_HISTORY_DIR`).
- The run's `ContextVar`s reset when `run_agent()` returns.

When the session ends (user exit or error):
- Background tasks (refresh loop, system-info loop, message queue, triggers) are cancelled and awaited (`UI.cleanup_background_tasks()` in `default/lifecycle.py`).

Control returns up through `LLMChatTask._exec_action` → `run_task_async` → `cli.run` → `serve_cli` → process exit.

---

## Cheat sheet: who owns what

| Concern | File |
|---------|------|
| CLI entry | `src/zrb/__main__.py` |
| Task tree resolution | `src/zrb/runner/cli.py`, `src/zrb/group/{any_group,group}.py` |
| Task execution lifecycle | `src/zrb/task/base/{execution,lifecycle,monitoring}.py` |
| `llm chat` task definition | `src/zrb/builtin/llm/chat.py` |
| Chat task + parts | `src/zrb/llm/orchestration/task/chat/{task,running,execution}.py` |
| Inner LLM task | `src/zrb/llm/orchestration/task/llm_task.py` |
| Agent factory | `src/zrb/llm/engine/agent/common.py` |
| Run loop | `src/zrb/llm/engine/agent/run/runner.py` (`run_agent`), `src/zrb/llm/engine/agent/run/execution.py` (`_execution_loop`) |
| History sanitization | `src/zrb/llm/engine/agent/run/history_utils.py`, `src/zrb/llm/contracts/shared/message.py` |
| Retry / error classification | `src/zrb/llm/engine/agent/run/{retry_loop,error_classifier}.py` |
| Compression / summarisation | `src/zrb/llm/engine/summarizer/history_summarizer/summary_processor.py`, `src/zrb/llm/engine/summarizer/history_summarizer/summary_flow.py` |
| Default TUI | `src/zrb/llm/presentation/ui/default/ui.py` (composes `base/ui.py` + 9 parts: lifecycle, output, confirmation, selection, message editing, agent picker, side question, keybindings, previous message history) |
| HTTP chat UI | `src/zrb/runner/chat/http_ui.py` + SSE backend |
| Hooks | `src/zrb/llm/capabilities/hook/manager/manager.py`, `src/zrb/llm/capabilities/hook/execution/{creator,process_io,process_kill,matcher}.py`, `src/zrb/llm/capabilities/hook/agent_hook_registry.py`, `src/zrb/llm/capabilities/hook/builtin/memory_reviewer.py` |
| Sub-agents | `src/zrb/llm/orchestration/subagent/` |
| Permission policy | `src/zrb/llm/capabilities/permission/` |
| Persistence | `src/zrb/llm/capabilities/history_manager/file_history_manager/` |
| Snapshots | `src/zrb/llm/capabilities/snapshot/manager.py` |
| ContextVars index | `src/zrb/contextvars.py` |

---

## See Also

- [Architecture, Philosophy, & Conventions](../contributing/architecture.md) — *why* the framework looks like this
- [Maintainer Guide](../contributing/maintainer-guide.md) — context propagation, history sanitization, profiling
- [LLM Integration](./llm-integration.md) — public-facing usage of `LLMTask` / `LLMChatTask`
- [Tasks & Execution Lifecycle](../core-concepts/tasks-and-lifecycle.md) — the generic task lifecycle this doc layers on top of
- [Hooks](./hooks.md), [LLM Custom UI](./llm-custom-ui.md), [LSP Support](./lsp-support.md), [MCP Support](./mcp-support.md) — extension points

🔖 [Documentation Home](../README.md) > [LLM](./) > LLM Chat Request Lifecycle
