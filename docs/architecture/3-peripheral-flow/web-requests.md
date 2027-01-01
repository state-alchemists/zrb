🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > Web Requests

# Web Requests

> **Tier 3 · Peripheral flow** · Code: `src/zrb/runner/` · Read first: [Task Execution](../1-spine/task-execution.md)

`zrb server start` puts the same task tree you use on the command line behind a browser: a page per group and task, an API that starts a run, and a chat that streams the agent's replies. The one idea to take away: the web layer only admits requests and moves bytes; every run is an ordinary task run on the same engine.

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

- **A web server that runs tasks runs shell commands.** Anyone who can reach it can execute code, so an exposed server with weak credentials is a remote shell.
- **Runs outlive requests.** A deploy takes minutes and a dev server never ends; an HTTP request must not hold a connection open for that long.
- **Two runners can drift.** If the web had its own way of running a task, CLI and browser behavior would slowly stop matching.
- **Chat sessions share one agent.** Every browser tab talks to the same `llm chat` task, which holds one UI, one approval channel and one history manager at a time.
- **The CLI must stay fast.** Most invocations never start a server and should not load a web framework.

### Principles

1. **The web is another caller, not another engine.** A route resolves a URL to a task in the same group tree the CLI uses and calls the task's own `async_run`. The task, its session and its XCom are identical whichever runner started it. → [ADR-0032](../../adr/adr-0032.md)

2. **Loopback by default; exposed means secured.** The server binds to `127.0.0.1` unless told otherwise. Any other bind refuses to start without authentication and real credentials, and there is no override flag. → [ADR-0034](../../adr/adr-0034.md), [ADR-0035](../../adr/adr-0035.md)

3. **The web stack loads only when the server starts.** FastAPI, Uvicorn and the route tree are imported inside the `start-server` task, so `zrb <anything else>` never pays for them. → [ADR-0033](../../adr/adr-0033.md)

4. **One shared chat task, wired per conversation.** A chat session does not get its own agent. For each message the runner binds the session's history store, UI, approval channel and hook manager as a `ConversationWiring` (`src/zrb/llm/orchestration/task/chat/conversation_wiring.py`), and the task's run reads them from there before its own fields, so the shared task is never changed and put back. Messages still run one at a time under a global lock, because a run writes the prompt manager's model onto the shared task. → [ADR-0176](../../adr/adr-0176.md)

5. **Web chat runs non-interactively and renders in the browser.** Each message is one non-interactive turn; the raw markdown is streamed and the browser renders it, instead of the terminal's Unicode pipeline. → [ADR-0240](../../adr/adr-0240.md), [ADR-0241](../../adr/adr-0241.md)

### Invariants

| Must stay true | If it breaks | Pinned by |
| --- | --- | --- |
| A non-loopback bind without auth and real credentials never starts | Task execution is published to the network | `test/runner/test_cli_server_bind.py::test_start_server_refuses_insecure_bind` |
| A host that cannot be proven loopback-only counts as exposed | A hostname that resolves to a LAN address skips the check | `test/runner/test_cli_server_bind.py::test_start_server_treats_unprovable_hosts_as_exposed` |
| Starting a task session schedules the run, records it for shutdown, and returns | HTTP timeouts are tied to task lifetime, or runs outlive the server | `test/runner/web_route/test_task_session_api_route.py::test_create_new_task_session_api_success` |
| A session log is served only under the task that wrote it | Access to one task leaks every other task's results | `test/runner/web_route/test_task_session_api_route.py::test_get_task_session_api_read_foreign_session` |
| Every chat route checks access to the `llm chat` task | An unauthorized user reaches the agent and its shell tool | `test/runner/chat/test_chat_api.py::test_routes_forbid_user_without_task_access` |
| A web message runs through its own conversation's wiring and never changes the shared chat task, even on cancel | One session's replies and approvals go to another session's browser | `test/runner/chat/test_chat_session_runner.py::test_a_message_runs_through_its_conversations_wiring` |
| A web chat message may attach only files the upload endpoint wrote (the path must resolve, symlinks followed, inside the upload directory) | A client names any server path and the agent reads it without a tool approval | `test/runner/chat/test_chat_api.py::test_post_message_rejects_a_path_outside_the_upload_dir` |
| Web chat messages run with `interactive` off | Every message replays full history and fires session-end hooks | `test/runner/chat/test_chat_session_runner.py::test_run_chat_session_success` |
| A web conversation keeps one hook manager across its messages (its own, or the chat task's configured `hook_manager`, shared by the task's conversations), goes `Idle` after `LLM_IDLE_COMPACTION_DELAY_MINUTES` and gets `SessionEnd` when it is released, each under its own session id; neither a message's end (`settle_background_hooks`) nor releasing one shuts a shared manager down | Turns the memory reviewer holds are lost with the message's throwaway manager, or reviewed under another conversation | `test/runner/chat/test_chat_session_quiet.py::test_server_shutdown_reviews_every_conversation_under_its_own_key` |
| With two tool calls pending, an answer that names no call resolves the oldest | Parallel approvals return 400 until the request timeout | `test/runner/chat/test_http_chat.py::TestParallelApprovals::test_an_answer_without_a_call_id_resolves_the_oldest_of_two` |
| A message posted while a tool waits on `ask_user` answers it | The tool blocks until the request timeout, behind the very turn that waits for it | `test/runner/chat/test_chat_api_message_answers.py::test_post_message_answers_a_waiting_ask_user` |
| Removing, evicting or shutting down a session releases everything it owns, one isolated step at a time | Sessions, polling tasks, shells and uploads accumulate in a long-running server | `test/runner/chat/test_chat_session_manager_cleanup.py::TestSessionRetention` |

## Realization

### The parts

```mermaid
flowchart TD
    Start[start_server] -->|guard, then| App[create_web_app]
    App --> Pages[page routes]
    App --> TaskApi[serve_task_session_api]
    App --> ChatApi[serve_chat_api]
    TaskApi -->|schedules| Run[BaseTask.async_run]
    ChatApi -->|starts| Runner[run_chat_session]
    Runner -->|one message at a time| Chat[LLMChatTask.async_run]
```

| Part | Where | What it is responsible for |
| --- | --- | --- |
| `start_server` | `src/zrb/runner/cli.py` | The `server start` task: the bind guard, building the app, serving it with Uvicorn |
| `create_web_app` | `src/zrb/runner/web_app.py` | The FastAPI app, its lifespan, and registering every route factory |
| Route factories (`serve_*`) | `src/zrb/runner/web_route/` | Plain functions that register handlers on the app; there are no route classes |
| `get_user_from_request` | `src/zrb/runner/web_util/user.py` | The request's user, from a bearer token or cookie, or the default user when auth is off |
| `serve_task_session_api` | `src/zrb/runner/web_route/task_session_api_route.py` | Starting a run, and reading back its state log |
| `serve_chat_api` | `src/zrb/runner/chat/chat_api_route.py` | Chat sessions, messages, approvals, and the SSE stream |
| `ChatSessionManager` | `src/zrb/runner/chat/chat_session_manager.py` | One bounded input and output queue per session, the idle-session eviction, and the global `task_lock` |
| `run_chat_session` | `src/zrb/runner/chat/chat_session_runner.py` | The per-session loop that feeds queued messages to the shared chat task, and fires `Idle` when the session goes quiet |
| `fire_session_end` | `src/zrb/runner/chat/chat_session_quiet.py` | A web conversation's `Idle` timer and its `SessionEnd`, on the conversation's hook manager; a shared one is drained by `ChatSessionManager.cancel_all_sessions`, not here |
| `SSEStreamResponse` | `src/zrb/runner/chat/sse_stream.py` | Turning a session's output queue into server-sent events |

### How it runs

**Starting the server.** `start_server` imports Uvicorn and `create_web_app` lazily, then checks the bind. A loopback address or `localhost` passes at once. Anything else needs auth on, and a password and secret key that are not empty, not the shipped defaults, and at least the minimum lengths `src/zrb/runner/cli.py` sets for each. Failing that, it prints every problem at once and exits with code 1 before the app is built. The check reads the `WebAuthConfig` it was given, so a programmatic override is checked too.

**Pages.** `/ui/...` resolves the path with `extract_node(..., web_only=True)` on the root group, checks access, and renders a Jinja template for the group or task. `web_only=True` is what keeps a `cli_only` task off the web at all: it is dropped from the walk, so its URL resolves to nothing. An unresolvable path answers a generic 404 — the resolution error's `Did you mean ...?` candidates are the names the group it stopped at offers, hidden ones included, so the page does not repeat them. Rendering a task page builds a context to show its inputs; it does not run the task.

**Starting a task run.** The browser posts the form to `/api/v1/task-sessions/<path>`:

```mermaid
sequenceDiagram
    participant C as client
    participant R as serve_task_session_api
    participant T as BaseTask
    C->>R: POST inputs
    R->>R: resolve path, check access
    R->>T: create_task(async_run(session))
    R-->>C: session name
    T->>T: run graph, write state log
```

The run gets a fresh `Session` with a web-mode `SharedContext`. Its asyncio task goes into a list the app owns, and is removed when it finishes. The browser then polls `GET` on the same path plus the session name, which reads the state log the engine has been writing ([Task Execution](../1-spine/task-execution.md)). The response maps inputs back to their original names. The asyncio task is named after the session, so the response also says `is_running`: whether this server still runs it. The page stops polling when the run finishes, or when it is unfinished and `is_running` is false on two polls a second apart. That happens when the server that ran it was stopped, and the page then shows the run as interrupted instead of waiting forever.

**Chat.** Opening `/api/v1/chat/sessions/<id>/streaming` creates the session if needed, gives it an `HTTPChatApprovalChannel`, starts `run_chat_session` as a background task, and returns an `SSEStreamResponse`. Messages arrive separately:

```mermaid
sequenceDiagram
    participant C as client
    participant M as ChatSessionManager
    participant W as run_chat_session
    participant T as LLMChatTask
    C->>M: POST message (send_input)
    W->>M: next message from input queue
    W->>W: take task_lock, bind ConversationWiring
    W->>T: async_run(session)
    T-->>M: replies via HTTPUI broadcast
    W->>W: unbind wiring, release lock
```

The browser reads replies from the output queue through the open SSE stream. A POST marked as an approval action is answered against the pending tool call instead of being queued; it may carry the `tool_call_id` it answers, and without one it answers the oldest pending call, the one the page shows first. A POST that arrives while a tool is blocked on `ask_user` is that tool's answer, delivered through the session's bound UI, not a new turn. A timeout or error is broadcast to the browser and the loop waits for the next message, so one bad request does not end the session.

**Stopping.** On shutdown the app lifespan cancels every task run in its list, waits up to `WEB_SHUTDOWN_TIMEOUT`, then cancels all chat sessions. A run that is still going when the wait expires is reported and left behind rather than allowed to abort the shutdown, so the chat sessions are cancelled either way. Cancelling a chat session runs the same release as removing one: its task, activity bucket, feature state, sub-agents, background shells and uploaded files, each step isolated so one failure does not spare the rest. Its `SessionEnd` flush (a memory review can run for minutes) is the one step that runs detached; a removal or eviction returns without waiting for it, but the shutdown waits for every pending flush.

**Bounds.** A long-running server keeps a bounded set of sessions. A session is evictable when no run, SSE reader or pending approval holds it; when a new session is created, evictable sessions idle past `SESSION_IDLE_TTL_SECONDS` go, then the longest idle ones while the count is over `MAX_SESSIONS`. An evicted session is released like a removed one, and its history stays on disk; neither waits for the `SessionEnd` flush, so creating or deleting a chat never blocks on a memory review. The output queue keeps only its newest `OUTPUT_QUEUE_MAXSIZE` chunks when nobody reads it; a full input queue answers a POST with 429.

### Variations

| Case | Where it is decided | What is different |
| --- | --- | --- |
| Auth disabled (loopback only) | `get_user_from_request` | Every request is a guest with super-admin rights |
| Auth enabled, no valid token or cookie | `get_user_from_request` | A guest that can reach only `guest_accessible_tasks` |
| Session ID names a delegated sub-agent | `resolve_llm_chat_task_for_session` | Resumed with that sub-agent's own `LLMChatTask`, never the main one; it still waits on the same global lock |
| `llm chat` not registered | `resolve_llm_chat_task_for_session` | An error is broadcast; chat routes have nothing to protect and pass through |
| A message posted while an approval is pending | `serve_chat_api` | Answers the approval (`y`/`n`/edited JSON) instead of entering the queue |
| A message posted while a tool waits on `ask_user` | `serve_chat_api` | Answers the question through the session's bound UI instead of entering the queue |
| GET with `list` as the session name | `serve_task_session_api` | Returns a page of logs between `from` and `to` (the last hour by default) |
| Path already names a session on POST | `serve_task_session_api` | 404: a POST only creates new sessions |

### Change it here

| To… | Open | Then run |
| --- | --- | --- |
| Change the bind guard or server startup | `src/zrb/runner/cli.py` | `test/runner/test_cli_server_bind.py` |
| Add a route or change app lifespan | `src/zrb/runner/web_app.py` | `test/runner/test_web.py` |
| Change a page | `src/zrb/runner/web_route/` | `test/runner/web_route/test_page_routes.py` |
| Change how task runs start or are read back | `src/zrb/runner/web_route/task_session_api_route.py` | `test/runner/web_route/test_task_session_api_route.py` |
| Change chat routes or approvals over HTTP | `src/zrb/runner/chat/chat_api_route.py` | `test/runner/chat/test_chat_api.py` |
| Change per-message wiring or the lock | `src/zrb/runner/chat/chat_session_runner.py`, `src/zrb/llm/orchestration/task/chat/conversation_wiring.py` | `test/runner/chat/test_chat_session_runner.py`, `test/llm/orchestration/task/chat/test_conversation_wiring.py` |

## See Also

- [Task Execution](../1-spine/task-execution.md) — the engine every web run calls into
- [Tool Call & Approval](tool-call-approval.md) — what the HTTP approval channel plugs into
- [Web UI](../../operations/web-ui.md) — using and configuring the web UI
- [Custom LLM UI](../../agent/custom-ui.md) — writing a UI like `HTTPUI`
- [LLM Chat Lifecycle](../chat-request-tour.md) — what one chat message does inside the task

🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > Web Requests
