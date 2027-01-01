🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Glossary

# Glossary

The words this repository uses as if they were ordinary English. Each entry is one line; follow the last column when the one line is not enough. For the rules behind the words, start at [Coding Conventions](coding-conventions.md) and [Which pattern do I reach for?](which-pattern.md).

| Term | What it means here | Read more |
| --- | --- | --- |
| **`Any*`** | An abstract extension point named `Any<Thing>` and kept in `any_<thing>.py` in the package that owns the concept. Callers type against it, never against an implementation. | [Framework Conventions](framework-conventions.md) R9, [ADR-0002](../adr/adr-0002.md) |
| **Part** | A class that adds behavior to one host and reads state it does not own: `<Owner><Aspect>` in a file named for the aspect, held by the owner and reached through public accessors. | [Which pattern → Mixin vs. part](which-pattern.md#the-one-hard-call-mixin-vs-part) |
| **Mixin** | A class that reads only state it sets itself, so any class may inherit it (`BufferedOutputMixin`, the `CFG` mixins). | [Which pattern → Mixin vs. part](which-pattern.md#the-one-hard-call-mixin-vs-part) |
| **Seam** | A module that names the contracts a higher layer registers into, so a lower layer can call upward without importing upward (`llm/contracts/shared/agent_runner.py`, `llm/contracts/shared/delegation_api.py`). | [The LLM Turn](../architecture/1-spine/llm-turn.md) |
| **L0–L4** | The five layers of `zrb.llm`, and its five directories: `contracts/` L0, `capabilities/` L1, `engine/` L2, `orchestration/` L3, `presentation/` L4. A module's layer is its first path segment, and a layer imports only itself and the layers below. | [Code Map → The LLM layers](code-map.md#the-llm-layers-at-a-glance), [ADR-0033](../adr/adr-0033.md) |
| **Registry** | An ordered or name-keyed collection users extend (`append_X`/`add_X`), owned by its manager. | [Framework Conventions](framework-conventions.md) R5/R6 |
| **Manager** | The object that owns one registry: it scans, holds and resolves that family of components. | [Which pattern](which-pattern.md) |
| **Factory** | A callable that builds a tool, prompt or UI for one run, so a config or permission change is read again on the next run. | [Tools](../architecture/2-extension-surface/tools.md) |
| **Capability** | The tag on a tool (`READ`, `EDIT`, `EXECUTE`, `NETWORK`, `DELEGATE`, `META`, `UNKNOWN`) that permission and sandbox rules branch on. | [Tools](../architecture/2-extension-surface/tools.md) |
| **Ambient state** | State published in a `ContextVar` and read where needed instead of being threaded through every signature. | [Context Propagation](../technical-specs/context-propagation.md) |
| **SharedContext / Session / Context** | The three tiers of run state: data shared by a whole run, the task graph and per-task status, then one task's own view. This `Session` (`src/zrb/session/`) is one DAG run, never a chat conversation. | [The System](../architecture/0-system/system.md) |
| **Conversation** | One chat with the agent: a name that keys its transcript, plus the UI, approval channel and hooks it talks through. No class is named for it. In the terminal it is set up in `BaseUI.__init__` (`src/zrb/llm/presentation/ui/base/ui.py`); in web chat it is a `ChatSession` (`src/zrb/runner/chat/chat_session.py`). Code calls its name a "session name" (`conversation_session_name`), and the `session/` package, the UI's `session` role and `session_message/` are three other things. | [Change Map](../architecture/change-map.md) |
| **Turn / run** | A turn is one user message and everything the agent does until it replies. A run is one call of `run_agent` (`src/zrb/llm/engine/agent/run/runner.py`); a turn is one top-level run, and a delegated sub-agent is a nested run. One run's state is a `RunScope` (`src/zrb/llm/contracts/shared/agent_state.py`). | [The LLM Turn](../architecture/1-spine/llm-turn.md) |
| **Task / DAG** | A unit of work, and the dependency graph the engine walks (`upstream`, `successor`). | [The Task Model](../architecture/1-spine/task-model.md) |
| **XCom** | The per-task FIFO queue through which one task hands a value to another. | [Context and XCom](../tasks/context-and-xcom.md) |
| **Env / Input / `*Attr`** | A user-supplied value, a declared input, and a deferred value evaluated against the live context at run time. `Tpl` is the rendered form of a string. | [Inputs](../tasks/inputs.md), [Environments](../tasks/environments.md) |
| **Scaffolder** | A task that generates files from templates, with `Tpl` rendering and content transformers. | [File Ops](../tasks/file-operations.md) |
| **Snapshot** | A copy of a file taken before a tool writes it, so `/rewind` can restore it. | [History & Compaction](../architecture/3-peripheral-flow/history-and-compaction.md) |
| **Sandbox** | Filesystem containment for tool calls (on by default): writes outside the writable roots and reads inside the deny-read list are refused, and subprocesses are OS-wrapped. | [Sandbox](../agent/sandbox.md) |
| **Prompt section / preset / profile** | A named piece of the system prompt, a named set of sections, and the model-capability ladder that picks one. | [Prompts](../architecture/2-extension-surface/prompts.md) |
| **Sub-agent / delegation** | A child agent run started by a tool, with its own session and an authority snapshot taken when it was delegated. | [Sub-agents](../architecture/2-extension-surface/sub-agents.md) |
| **Skill** | A `SKILL.md` (or `SKILL.py`) methodology the agent activates for a turn when the task matches it. | [Skills & Commands](../architecture/2-extension-surface/skills-and-commands.md) |
| **Hook** | A handler on a lifecycle event (`PreToolUse`, `Stop`, …), compatible with Claude Code's hook shape. | [Hooks](../architecture/2-extension-surface/hooks.md) |
| **Toolset** | A group of tools pydantic-ai exposes as one unit, including MCP and LSP toolsets. | [Tools](../architecture/2-extension-surface/tools.md) |
| **Worktree** | A second checkout of the same git repository at another path, used to run a change without moving the one you are in. | [Agent Workflow](agent-workflow.md) |
| **Change Map / Code Map / Feature Index** | A symptom-to-file lookup, a directory-to-contents map, and a generated list of every file of one feature. They answer different questions; none replaces the architecture pages. | [Change Map](../architecture/change-map.md), [Code Map](code-map.md), [Feature Index](feature-index.md) |

## Related

- [Coding Conventions](coding-conventions.md): the rules these terms come from
- [Which pattern do I reach for?](which-pattern.md): Mixin, part, registry and the other patterns in use
- [Architecture](../architecture/README.md): the design the layers and tiers belong to
- [ADR index](../adr/README.md): the decision behind a term

---

🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Glossary
