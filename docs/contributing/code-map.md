🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Code Map

# Code Map

Where code lives, by directory. Hold this orientation before you open a file; `ls src/zrb/`, each module's docstring and its test are the authority.

There is one map per question:

- **Code Map (this page)**: which directory owns a kind of code, including the LLM layers.
- **[Feature Index](feature-index.md)**: every file of one feature across layers (dictation, memory, hooks). Generated.
- **[Change Map](../architecture/change-map.md)**: from an intent or a symptom to the file.
- **[Architecture](../architecture/README.md)**: the design behind a subsystem.

## Table of Contents

- [The top level of `src/zrb/`](#the-top-level-of-srczrb)
- [The LLM layers at a glance](#the-llm-layers-at-a-glance)
- [Inside `llm/`](#inside-llm)
- [Built-in skills and agents](#built-in-skills-and-agents)
- [An `__init__.py` is optional](#an-__init__py-is-optional)
- [Test tree](#test-tree)
- [Registration steps that fail silently without a test](#registration-steps-that-fail-silently-without-a-test)
- [Where a lower layer reaches a higher one](#where-a-lower-layer-reaches-a-higher-one)
- [Related](#related)

## The top level of `src/zrb/`

| Path | What is in it |
| --- | --- |
| `attr/`, `env/`, `input/` | Deferred-evaluation attribute types, `Env`, `Input` |
| `builtin/` | Pre-packaged user-executable tasks (`zrb <group> <task>`) |
| `callback/`, `xcom/` | Task callbacks, and the per-task FIFO queue tasks exchange values through |
| `cmd/`, `content_transformer/` | Building and running shell and SSH commands: the `command/` package keeps `run_command` and its public re-exports, while `policy`, `shell`, `process` and `stream` own one job each; `remote.py` builds the SSH script. `Scaffolder` content rewriting |
| `config/` | The `CFG` singleton, composed from mixins under `mixins/`. `CFG.FOO` access stays flat regardless of which mixin owns it |
| `context/`, `session/`, `session_state_log/`, `session_state_logger/` | Three-tier context (SharedContext → Session → Context) and run state. A `Session` here is one DAG run, not a chat conversation: a conversation is made in `llm/presentation/ui/base/ui.py` (`BaseUI.__init__`), or is a `ChatSession` in `runner/chat/` (see [Glossary → Conversation](glossary.md)) |
| `dot_dict/`, `util/` | `DotDict`, plus string/file/truncation helpers. `util/load.py` does not import `zrb.context`: `zrb.context.any_context` registers its error printer into it, and `PACKAGE_CYCLE_ALLOWLIST` in `test/architecture/test_circular_import_allowlist.py` stays empty |
| `git/` | Git commands and subtree config behind the `zrb git` builtins |
| `group/`, `task_status/` | CLI group tree (`root_group.py` registers the tree so `llm/` need not import `runner/`), per-task status tracking |
| `llm/` | Everything LLM: see [The LLM layers at a glance](#the-llm-layers-at-a-glance) |
| `llm_plugin/` | The built-in skills and agents that ship with zrb |
| `plugin/` | `zrb.plugin`, the versioned surface plugins in other repositories import (ADR-0203): `__init__.py` (core exports), `ui.py`, `media.py`, `version.py` (`PLUGIN_API_VERSION`, `require_plugin_api`), `chat.py` (`on_chat`) and `lazy_exports.py` (the one PEP 562 resolver). Nothing else under `src/zrb` imports it |
| `remote/` | `Host`/`Target` inventories (`inventory.py`: `host_inventory`, `target_inventory`), the fan-out executor (`execution.py`) and the result `report.py` behind `zrb remote run/check` (ADR-0291, ADR-0292) |
| `runner/` | `cli.py`, `web_app.py` + `web_route/`, `web_bind.py` (the fail-closed bind check), and `chat/` (the chat session HTTP layer: `chat_api_route.py` serves it, `chat_session_runner.py` runs a message, `chat_session_manager.py` creates and releases conversations, `chat_session_quiet.py` fires `Idle` and `SessionEnd`) |
| `task/` | The task engine: `BaseTask`, `Task`, `CmdTask`, `HttpCheck`, `TcpCheck`, `Scheduler`, `Scaffolder`, `RsyncTask`, and the `make_task` decorator. Shared constructor keywords live once in `base/params.py` |
| `contextvars.py` | Canonical index of every ambient `ContextVar`, its owning module, and its typed wrapper |

## The LLM layers at a glance

`llm/` has five directories, `contracts/ capabilities/ engine/ orchestration/ presentation/`, and a path states its layer. The layering ratchet reads a unit's layer from the directory it sits in. A lower layer never imports a higher one, and units within a layer have no mutual cycles ([ADR-0047](../adr/adr-0047.md)).

| Layer | Directory | What it holds |
| --- | --- | --- |
| **L0** | `contracts/`, plus `presentation/ui/fallback/` | Leaf contracts, config, memory store, types, and the three seams lower layers call through |
| **L1** | `capabilities/` | The eleven units a run uses but does not decide: tool, tool_call, prompt, hook, permission, approval, sandbox, history_manager, skill, lsp, snapshot |
| **L2** | `engine/` | `agent/` (the run loop and the built-in tool seed) and `summarizer/` |
| **L3** | `orchestration/` | `task/` (`LLMChatTask`), `subagent/` (personas, live sessions), `common_tools.py`, `custom_command/`, `resumed_session.py` |
| **L4** | `presentation/` | `ui/` (terminal and web), and the media units beside it: `speech`, `dictation`, `camera`, `screenshot`, `voice`, `emotion`, `typed` |

Lower layers reach higher ones through three L0 facades, so they never import the engine or the sub-agent package:

| I need to… | Import from |
| --- | --- |
| Build or run an agent from a tool or hook | `zrb.llm.contracts.shared.agent_runner` (`create_agent`, `run_agent`), not `zrb.llm.engine.agent` |
| Delegate from a tool | `zrb.llm.contracts.shared.delegation_api` (`default_sub_agent_manager`, `get_live_session_registry`, `start_titling`) |
| Run one sub-agent turn (the delegate tool and a live-session continuation both do) | `zrb.llm.contracts.shared.subagent_turn` (`SubAgentTurn`, `run_subagent_turn`) |
| Resume a delegated session as a chat task | `zrb.llm.orchestration.resumed_session` (`create_resumed_chat_task`) |
| Describe an image or audio for a text-only model | `zrb.llm.capabilities.tool.multimodal_describe` |

Three guards hold the layers: `test/architecture/test_llm_layering_ratchet.py` (both `KNOWN_UPWARD_EDGES` and `KNOWN_SAME_LAYER_CYCLES` are empty and stay so), `test/architecture/test_circular_import_allowlist.py` (the circular-import allowlist, which may only shrink) and `test/architecture/test_boundaries.py` (extension-point naming, `Any*`).

## Inside `llm/`

| Path | What is in it |
| --- | --- |
| `contracts/shared/` | Shared L0 vocabulary (ADR-0048): ambient state (`ambient_state`, `agent_state`, `agent_activity`, `agent_tool_result`); three registration seams (`agent_runner`, `delegation_api`, `in_flight_work`, checked by `test/architecture/test_seam_module_imports.py` to keep `TYPE_CHECKING`-only contract imports); `sub_agent_build`, `tool_registry`, message shapes (`message`, `message_text`); runtime helpers (`shell_cut`, `stream_observer`, `input_source`, `factory_resolver`, `feature_config`, `usage_log`, `request_log` per [ADR-0099](../adr/adr-0099.md), [ADR-0101](../adr/adr-0101.md)); and prompt text (`prompt_text`, `markdown/`). |
| `engine/agent/` | Agent construction and the run loop. `run/runner.py` is the entry point; `gates.py` enforces permission denials and the sandbox. `tool_seed.py` writes down the built-in tool surface and installs it as `tool_registry`'s lazy seed when the module is imported, so the engine answers "what is `Read`?" without reaching a host. Its contracts are `any_agent.py`, `any_agent_result.py` and `any_agent_runner.py`. The L0 facade `shared/agent_runner.py` names `create_agent`/`run_agent` for lower layers, and the two protocols under `if TYPE_CHECKING:` |
| `orchestration/subagent/` | Sub-agent definitions, discovery and delegation sessions — a layer above `agent/`. Its contracts are `any_sub_agent_definition.py`, `any_sub_agent_manager.py`, `any_live_sub_agent_session.py` and `any_live_session_registry.py`. Nothing in `agent/` imports it: an agent hook resolves its `tools:` against `shared/tool_registry.py`. `KNOWN_UPWARD_EDGES` (`test/architecture/test_llm_layering_ratchet.py`) is empty, and may only stay that way |
| `presentation/ui/` | The UI implementations; `AnyUI` lives in `presentation/ui/any_ui/__init__.py` and its role contracts split between `contracts/ui/` (`any_ui_input.py`, `any_ui_picker.py`, `any_agent_output.py`, `any_ui_message_sink.py`) at L0 and `presentation/ui/any_ui/` (`display.py`, `session.py`, `tools.py`) at L4. Every role is reached as an accessor — `ui.display`, `ui.input`, `ui.picker`, `ui.session`, `ui.tools` — so the aggregate declares nine members, not fifty. `MultiUI` — the composite that fans one turn out to several interfaces — is a package, `presentation/ui/multi/`, with one module per job (`state`, `fanout`, `tools`, `turn`, `streaming`, `input`, `run`). The prompt_toolkit TUI lives under `presentation/ui/default/app/` |
| `presentation/ui/fallback/` | The UI pieces L0 may construct (`StdUI`, `UIStateDefaultsMixin`, the `resolve_ui`/`create_combined_ui` resolver). It is a floor inside `presentation/ui/`: `presentation/ui/__init__.py` imports nothing eagerly and the layering ratchet scores this prefix as L0, so a headless run reaches it without loading prompt_toolkit |
| `capabilities/approval/`, `capabilities/permission/` | The approval channel, and the permission ruleset (`policy.py`, `state.py`) |
| `contracts/config/` | LLM-specific config: model resolution, the rate limiter |
| `orchestration/custom_command/` | Slash commands that answer without the model: `usage/` (`/usage`), `goal/` (`/goal`), `todo/` (`/todo`) and the skills built from markdown. `message_expansion.py` turns typed slash commands and `@agent` mentions into what the agent sees; `session_state.py` holds what the three panels share — the session a UI is showing, and how a stored timestamp reads in a panel |
| `capabilities/history_manager/`, `engine/summarizer/` | Conversation persistence and two-tier summarization |
| `capabilities/hook/` | Claude-compatible lifecycle hooks: `manager/` registers and runs them, `builtin/` holds the hooks zrb ships (the memory reviewer, its batch and recall are `memory_*.py`). What a hook returns is applied by the engine, in `engine/agent/run/runner.py` and `hook_result_extractor.py` |
| `capabilities/session_message/` | Messaging between separate chat sessions on one machine: the shared `store` (presence records, per-conversation inboxes) and the receiving chat's `inbox_watcher` (ADR-0183). The `ListSessions`/`SendMessageToSession` tools are `capabilities/tool/session_message.py` |
| `capabilities/lsp/`, `capabilities/sandbox/`, `capabilities/snapshot/` | Language-server clients, the filesystem sandbox, filesystem snapshots |
| `contracts/memory/` | The persistent store behind `Remember`/`Forget`/`SearchMemory` — `paths`, `model` (the fact and diary shapes), `vocabulary`, `validation`, `cue_check`, `body_check`, `period_id` and `channel_guard` (the write checks), `store` (the locked write transaction, with `fact_cache` re-reading only changed fact files), `retention` (pruning old log days and receipts), `render` (the core, `## Recent` and the delta), `search` (the entry point; `search_fact`, `search_diary`, `search_log`, `search_cue`, `search_match` and `search_index` hold one source or concern each), and `migrate` (a notes directory → memory, on first use or by `zrb memory migrate`). A leaf: it imports `config` and `util` only. See ADR-0116, ADR-0118, ADR-0119 |
| `presentation/camera/`, `presentation/screenshot/`, `presentation/dictation/`, `presentation/speech/`, `presentation/emotion/`, `presentation/typed/` | Optional chat features — `/photo`, `/screenshot`, speech-to-text input, replies read aloud, the reply's and the prompt's emotion fired as a hook, and remote page text-box input (`enable_typed_input`). Each is one `enable_*` call (most with a config dataclass and `backend/` package; `emotion/` and `typed/` have no `backend/` package). None is known to the UI (ADR-0205) |
| `presentation/face_server/` | Remote streams for the face page's microphone, speaker and text box |
| `presentation/voice/` | The Pipecat STT/TTS service registry that `dictation/` and `speech/` select their backend from |
| `capabilities/prompt/` | System-prompt composition — `manager.py`, `profile.py`, `live_context/`. The text it composes comes from `shared/prompt_text.py`, which reads a section by name and fills its placeholders; that half is L0, because a tool building its own small agent needs a system prompt and `tool/` may not import `prompt/` |
| `capabilities/skill/` | Skill discovery and activation |
| `orchestration/task/` | `llm_task.py` (`LLMTask`) and `task/chat/` (`LLMChatTask`) — both `BaseTask` subclasses that build pydantic-ai agents internally. `task/chat/conversation_wiring.py` is what one web conversation lends the shared `LLMChatTask` for a run (history, UI, approval channel, hook manager); a run reads it before the task's own fields |
| `capabilities/tool/` | Agent-callable tools, grouped by domain: `file/`, `delegate/`, `shell/`, `plan/`, `web/`, `code/` and `memory/` are packages whose `__init__` re-exports their public names; a tool that is one module stays a module |
| `capabilities/tool_call/` | Tool-call rendering, argument formatting, and tool policies |
| `contracts/util/` | LLM-side helpers: streaming, PDF/clipboard capture, history formatting, model capabilities. A leaf: it imports nothing from `zrb.llm` at runtime but `contracts/types.py`, so `shared/` can depend on it without a cycle |
| `orchestration/common_tools.py` | Registers the shared baseline used by `LLMChatTask`, `LLMTask` and `SubAgentManager` |
| `orchestration/resumed_session.py` | Builds the `LLMChatTask` a resumed delegated session runs as. A third unit of the orchestration layer, so `subagent/` and `task/` never name each other: this module names `task/` lazily, and `subagent/` names this one |

## Built-in skills and agents

`llm_plugin/` is split into core and optional content: `core_skills/` (always-on methodology baseline), `skills/` (utility skills, gated by `CFG.LLM_BUILTIN_SKILLS_ENABLED`), `core_agents/` (always-on sub-agents), and `agents/` (optional sub-agents, gated by `CFG.LLM_BUILTIN_AGENTS_ENABLED`). Each skill is `SKILL.md` or `SKILL.py`; each agent is `*.agent.md`. The toggles suppress only optional built-in content — user, project and plugin skills and agents always load (ADR-0113).

## An `__init__.py` is optional

A package here does not need an `__init__.py`: many directories under `src/zrb` are implicit namespace packages, including packages a reader works in daily (`cmd/`, `util/`, `config/`, `group/`, `runner/`). The file earns its place two ways: it curates names with a re-export (`llm/presentation/ui/`, `llm/capabilities/tool/`), or it carries a package-level note (`llm/contracts/shared/` explains its layer rule). `zrb/llm/` itself has none, so that a narrow `zrb.llm.capabilities.sandbox` import does not pull the whole LLM stack. Add one when the package has something to curate or say — not to make it "real".

## Test tree

`test/` mirrors the `src/` hierarchy. The mirror is a *naming* rule, not a completeness claim: where a test exists it sits at the mirrored path, but many modules are covered through a caller instead. `test/architecture/test_test_tree_mirrors_src.py` checks the shape.

## Registration steps that fail silently without a test


- **A new task under `builtin/`** must also be imported in `builtin/__init__.py` and added to its `__all__`, or it never appears in the CLI. Guarded by `test/builtin/test_registration_completeness.py`, including the scan for a module `__init__.py` never imports. A task that exists only as another task's `upstream=` dependency belongs in that file's `INTERNAL_TASKS` map, with its reason.
- **A new tool under `llm/capabilities/tool/`** must `tag()` itself with a `Capability` where it is defined *and* be exported and appended in `llm/engine/agent/tool_seed.py` (`seed_default_tools`), or it resolves to `Capability.UNKNOWN` (denied in plan mode). Guarded by `test_every_registered_tool_carries_a_known_capability` in `test/llm/orchestration/test_common_tools.py`. A *third-party* or MCP tool may stay untagged — `UNKNOWN` is deliberately safe-by-default there.

## Where a lower layer reaches a higher one

`hook/manager/manager.py` builds a `HookType.AGENT` hook through a registration seam (`hook/agent_hook_registry.py`), because `zrb.llm.engine.agent` itself depends on `hook.manager`. The real builder (`agent/hook_agent.py`) registers when any name re-exported by `zrb.llm.engine.agent` is first resolved (ADR-0049, ADR-0050); if it is missing, the hook fails with a logged warning instead of crashing. The engine also registers its agent-runner adapter at import (`register_agent_runner`), so lower layers call `zrb.llm.contracts.shared.agent_runner.create_agent`/`run_agent`.

**The prompt system**: `src/zrb/llm/capabilities/prompt/manager.py` composes, and section wording lives in `src/zrb/llm/contracts/shared/markdown/`, read by `src/zrb/llm/contracts/shared/prompt_text.py`. See [Prompts](../architecture/2-extension-surface/prompts.md) for the design, defaults and profile ladder, and [ADR-0110](../adr/adr-0110.md) for the invariants.

## Related

- [Feature Index](feature-index.md): every file of one feature across layers
- [Change Map](../architecture/change-map.md): from a symptom or intent to the file
- [Architecture](../architecture/README.md): the design of each subsystem
- [Glossary](glossary.md): what a term such as Session or Conversation means here
- [Which pattern do I reach for?](which-pattern.md): where a new piece of code belongs
- [Coding Conventions → Layout and dependencies](coding-conventions.md#layout-and-dependencies): the rules behind the layout
- [Maintainer Guide](maintainer-guide.md): running the guards that protect the layout

---

🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Code Map
