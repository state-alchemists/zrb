🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > UI

# UI

> **Tier 2 · Extension surface** · Code: `src/zrb/llm/presentation/ui/` · Read first: [The LLM Turn](../1-spine/llm-turn.md)

The UI is whatever shows the agent's output and brings back the user's answers: the full-screen terminal, plain stdin/stdout, the web chat, a chat bot, or several of them at once. This page covers how one agent run talks to any of them through the same small contract. The one idea to take away: the agent never knows which screen it is on.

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

- **The same run must work on very different surfaces.** A terminal repaints a full screen, a browser gets events over HTTP, a bot answers whenever the user replies. The agent loop cannot carry code for each.
- **Asking is harder than showing.** An approval or a question suspends the turn until someone answers, and the answer may come from any surface, or from none if a connection dies.
- **Sub-agents share one human.** Several children may run at once, each streaming output and each needing approval, on a screen that belongs to the parent.
- **Users write their own backends.** zrb cannot know them in advance, so the contract has to be small enough to implement and stable enough not to break them.

### Principles

1. **The run talks to one contract, never to a screen.** The agent loop, tools and approval channel only call the abstract UI methods: append output, ask the user, run a command. Terminal, web and bot are interchangeable implementations, so a task runs the same everywhere. → [ADR-0002](../../adr/adr-0002.md), [ADR-0032](../../adr/adr-0032.md)

2. **The UI is ambient for the length of a run.** The active UI is bound in a context variable when a run starts and reset when it ends. A nested run, such as a tool or a sub-agent, inherits it without every signature passing it along, unless the caller hands it a different one. → [ADR-0004](../../adr/adr-0004.md)

3. **A question returns a string, and richer input is optional.** Asking the user always resolves to text. Arrow-key choice is an extra method with a text fallback built into the shared base, so a backend that only knows text still answers every question and approval. → [ADR-0218](../../adr/adr-0218.md)

4. **Sub-agents buffer their output; only the parent talks to the human.** Each child writes into its own buffer and forwards its questions to the parent UI. The screen stays readable, and parallel children queue their approvals instead of fighting over the input line. → [ADR-0173](../../adr/adr-0173.md)

5. **Each surface renders in its own way, and the UI knows no features.** The web receives raw markdown and renders it in the browser; the terminal renders it itself. Optional features such as dictation and speech reach the UI only through generic hooks (status badges, triggers, turn cancellation), so no UI class imports them. → [ADR-0241](../../adr/adr-0241.md), [ADR-0208](../../adr/adr-0208.md)

### Invariants

Each one fails silently if broken: the chat keeps running and output or answers go to the wrong place.

| Must stay true | If it breaks | Pinned by |
| --- | --- | --- |
| One failing surface does not stop output to the others | A dropped web connection kills the terminal session too | `test/llm/presentation/ui/multi/test_multi_ui_fanout.py::test_append_to_output_handles_exception` |
| A surface that errors cannot answer a question | A network error approves or denies a tool call with no human input | `test/llm/presentation/ui/multi/test_multi_ui_confirmation.py::test_failing_child_does_not_win_the_race` |
| Answering one question leaves other open questions waiting | Approving one sub-agent silently cancels another's prompt | `test/llm/presentation/ui/multi/test_multi_ui_confirmation.py::test_answering_one_race_leaves_a_concurrent_race_waiting` |
| Parallel sub-agents do not wait for each other's approval | Every sibling's approval queues behind the first unanswered one | `test/llm/presentation/ui/buffered/test_buffered_ui.py::test_buffered_ui_shared_lock_does_not_block_sibling_enqueue` |
| With several surfaces, session name and model come from the primary one | The session identity or approval mode changes depending on list order | `test/llm/presentation/ui/multi/test_multi_ui.py::test_session_config_comes_from_the_primary_child_not_the_first` |
| The web gets markdown source, not terminal-rendered text | The browser shows ANSI codes and Unicode-art instead of rendered output | `test/runner/chat/test_http_ui.py::test_append_markdown_broadcasts_raw_text_as_markdown_kind` |
| A nested run with no UI argument uses the parent's UI | A sub-agent's output and questions go to stderr instead of the user's screen | **unpinned** |

## Realization

### The parts

```mermaid
flowchart TD
    Any[AnyUI] --> Base[BaseUI]
    Base --> Term[UI: terminal]
    Base --> Simple[SimpleUI]
    Simple --> Event[EventDrivenUI]
    Event --> Web[HTTPUI]
    Any --> Std[StdUI]
    Any --> Multi[MultiUI]
    Any --> Buf[BufferedUI]
```

| Part | Where | What it is responsible for |
| --- | --- | --- |
| `AnyUI` | `src/zrb/llm/presentation/ui/any_ui/__init__.py` | The contract's nine members: `append_to_output`, `run_async`, `is_local`, `multi_ui_parent`, and five role accessors — `display` (`AnyUIDisplay`), `input` (`AnyUIInput`), `picker` (`AnyUIPicker`), `session` (`AnyUISession`), and `tools` (`AnyUITools`). It sits beside the implementations, and `ui/__init__.py` imports nothing eagerly, so naming the contract does not load the terminal client |
| `BaseUI` | `src/zrb/llm/presentation/ui/base/ui.py`, `src/zrb/llm/presentation/ui/base/messaging.py` | Shared chat logic: slash commands, history replay, snapshots, the side-question destination (`begin_side_question` and the three methods that end it), and the text fallback for `ask_user_choice`; the message queue, its loop and its submissions live in `messaging.py`. A turn is `stream_ai_response`, which is one call into `run_turn` |
| `run_turn` | `src/zrb/llm/presentation/ui/turn_execution.py` | The one chat turn: the pre-turn snapshot, the header, the session it runs in (`create_turn_session`), the mode, the run, the answer handed to the display role, and both failure paths. It resets `last_result_data` before the run, so a failed turn cannot leave the previous reply as `last_output`. Beside it: `turn_snapshot.py` (the snapshot before a turn) and `turn_hooks.py` (the hooks around it) |
| `UI` | `src/zrb/llm/presentation/ui/default/ui.py` | The full-screen prompt_toolkit terminal, built from parts: `UIOutput` (rendering), `UIConfirmation` (the approval queue), selection and keybindings |
| `SimpleUI`, `EventDrivenUI` | `src/zrb/llm/presentation/ui/simple_ui_base.py`, `src/zrb/llm/presentation/ui/event_driven/ui.py` | The small extension levels: write `print` and `get_input`, or `print` and `start_event_loop` |
| `StdUI` | `src/zrb/llm/presentation/ui/fallback/std_ui.py` | Plain terminal output and input; the fallback when nothing else is configured, in the package's L0 floor so a headless run does not load the rest |
| `MultiUI` | `src/zrb/llm/presentation/ui/multi/` | Several surfaces as one: broadcast output, race input, one shared turn queue, state from the primary child. A package, one module per job: `state`, `fanout`, `tools`, `turn`, `streaming`, `input`, `run` |
| `BufferedUI` | `src/zrb/llm/presentation/ui/buffered/ui.py` | A sub-agent's view: its own output buffer, prompts forwarded to the parent |
| `HTTPUI` | `src/zrb/runner/chat/http_ui.py` | The web chat: output as session broadcasts, input from the session queue; built by `create_http_ui_factory` |
| `create_ui_factory` | `src/zrb/llm/presentation/ui/ui_factory.py` | Turning a UI class into a factory a chat task can register |
| `create_combined_ui` | `src/zrb/llm/presentation/ui/fallback/resolution.py` | Normalizing a UI or a list: one stays one, many become the `MultiUI` the presentation layer registers |
| `run_interactive_session` | `src/zrb/llm/presentation/ui/session.py` | Building the session's UI, replaying the stored conversation onto it, running its loop and reading its last output |

### How it runs

**Choosing the UI.** An interactive `zrb llm chat` builds its UI in `run_interactive_session` (`src/zrb/llm/presentation/ui/session.py`), after history and the first message are known. The task reaches it through `src/zrb/llm/contracts/shared/session_presentation.py`, so `task/` never imports `ui/`. It collects the task's UIs and calls each registered factory. Then:

- nothing configured → the built-in terminal `UI`;
- configured UIs with the default UI turned off → that one UI, or a `MultiUI` of several;
- configured UIs plus the default → a `MultiUI` with the terminal first, as the primary child.

A non-interactive run (the web chat posts each message this way) attaches factory UIs to the task instead, and the run falls back to `StdUI` when there is none.

**Running a turn.** The user's message goes through the UI's queue, so turns run one at a time. Every submission joins that queue and stays there while it is still editable — the terminal lists what is waiting above the input, where `↑` recalls it for editing and `Ctrl+X` drops it ([ADR-0228](../../adr/adr-0228.md), [ADR-0229](../../adr/adr-0229.md), [ADR-0230](../../adr/adr-0230.md)). The running turn then hands itself the ready entries at its next checkpoint, leaving behind the one being edited and any younger than its grace; `Ctrl+G` sends everything now, into the live run or by interrupting the turn that has none ([ADR-0231](../../adr/adr-0231.md), [ADR-0232](../../adr/adr-0232.md)).

```mermaid
sequenceDiagram
    participant U as User
    participant B as BaseUI
    participant T as LLMTask
    participant R as run_agent
    U->>B: type a message
    B->>T: set_ui, then async_run
    T->>R: run with this UI
    R->>B: append_to_output(text, kind)
    R->>B: ask_user (approval)
    U->>B: answer
    B-->>R: answer text
    R-->>T: result
    T-->>B: final text, shown by append_markdown
```

`run_agent` resolves the UI in `resolve_context_dependencies` (`src/zrb/llm/engine/agent/run/setup.py`): the explicit argument, else the ambient `get_current_ui()`, else a new `StdUI`, normalized by `create_combined_ui` (`src/zrb/llm/presentation/ui/fallback/resolution.py`). Two or more UIs become the `MultiUI` that `ui/multi/` registers when the presentation package loads. The result becomes the `ui` of the run's `RunScope`, bound on an `ExitStack` and reset when the run ends.

**Asking the user.** By default an approval goes through the CLI prompt, `ToolCallHandler.handle`, which writes the prompt and waits on `ask_user`. When a remote approval channel is configured, a `TerminalApprovalChannel` races it inside a `MultiplexApprovalChannel`. In a `MultiUI`, it races all children at once and the first real answer wins, cancelling the rest. The turn is suspended at that `await`; the UI's own event loop keeps running and delivers the answer. In the terminal, `UIConfirmation` queues concurrent prompts and shows one at a time. See [Tool Call & Approval](../3-peripheral-flow/tool-call-approval.md) for what happens to the answer.

### Variations

| Case | Where it is decided | What is different |
| --- | --- | --- |
| Several surfaces | `MultiUI` | Output goes to all; every child is asked and the first real answer wins, the rest are cancelled; turns run through one shared queue |
| The web chat | `create_http_ui_factory` | Output becomes server-sent events; the final answer is sent as raw markdown for the browser to render |
| A sub-agent | `BufferedUI`, created in `src/zrb/llm/capabilities/tool/delegate/tool.py` and `src/zrb/llm/capabilities/tool/delegate/fan_out.py` | Output stays in the child's buffer until flushed; the lock covers only the write to the parent, not the wait for the answer |
| A choice question | `ask_user_choice` | The terminals show an arrow-key picker; every other UI gets numbered text from `BaseUI` |
| A `/btw` side question | `BaseUI` side-question methods, overridden by the terminal | The terminal shows the question and its answer in a panel above the input, holding the focus so `↑`/`↓` scroll the answer, and `Enter` or `Esc` closes it; every other UI renders both into the transcript ([ADR-0219](../../adr/adr-0219.md), [ADR-0221](../../adr/adr-0221.md)) |
| A shell command from the UI | `UI.run_interactive_command` | Hands the real terminal to the subprocess, then takes the screen back |
| A custom backend | `create_ui_factory` | Pick a level (`SimpleUI`, `EventDrivenUI` or `BaseUI`) and write only that level's methods — see [Custom UI](../../agent/custom-ui.md) |

### Change it here

| To… | Open | Then run |
| --- | --- | --- |
| Change the UI contract | `src/zrb/llm/presentation/ui/any_ui/__init__.py` | `test/llm/presentation/ui/test_extension_levels.py` |
| Change the queue, turn or command handling | `src/zrb/llm/presentation/ui/base/` | `test/llm/presentation/ui/base/` |
| Change terminal rendering or keys | `src/zrb/llm/presentation/ui/default/` | `test/llm/presentation/ui/default/` |
| Change which UI a chat picks | `src/zrb/llm/presentation/ui/session.py` | `test/llm/orchestration/task/chat/test_running_sessions.py` |
| Change multi-surface fan-out or input races | `src/zrb/llm/presentation/ui/multi/` | `test/llm/presentation/ui/multi/test_multi_ui_confirmation.py`, `test/llm/presentation/ui/multi/test_multi_ui_fanout.py` |
| Change sub-agent buffering | `src/zrb/llm/presentation/ui/buffered/ui.py` | `test/llm/presentation/ui/buffered/test_buffered_ui.py` |
| Change the web output or input | `src/zrb/runner/chat/http_ui.py` | `test/runner/chat/test_http_ui.py` |

## See Also

- [The LLM Turn](../1-spine/llm-turn.md) — the run that calls the UI
- [Tool Call & Approval](../3-peripheral-flow/tool-call-approval.md) — what an approval decides
- [Sub-agents](sub-agents.md) — where `BufferedUI` is created
- [Web Requests](../3-peripheral-flow/web-requests.md) — the web runner behind `HTTPUI`
- [Dictation & Barge-in](../3-peripheral-flow/dictation-barge-in.md) — an optional feature that reaches the UI only through generic hooks
- [Custom UI](../../agent/custom-ui.md) — how to build and register a backend

🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > UI
