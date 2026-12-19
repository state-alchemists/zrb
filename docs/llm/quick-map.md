🔖 [Documentation Home](../README.md) > [LLM](./) > Quick Map

# Quick Map (LLM at a glance)

Use this page as the short orientation to the LLM subsystem. For deep details, follow the links. It is the LLM slice only: the whole tree is in the [Code Map](../contributing/code-map.md), and the design is in [Architecture](../architecture/README.md).

- Layers: L0 (contracts/leafs), L1 (capabilities), L2 (engine), L3 (orchestration), L4 (presentation). Lower layers never import higher ones and units within a layer have no mutual cycles — both `KNOWN_UPWARD_EDGES` and `KNOWN_SAME_LAYER_CYCLES` in `test/architecture/test_llm_layering_ratchet.py` are empty. Shared behaviour is exposed via L0 facades and registries. See [ADR-0033](../adr/adr-0033.md).
- Build/run agents from lower layers: import `from zrb.llm.contracts.shared.agent_runner import create_agent, run_agent` (not `zrb.llm.engine.agent`).
- Delegation from tools: `from zrb.llm.contracts.shared.delegation_api import default_sub_agent_manager, get_live_session_registry, start_titling`.
- Resume a delegated session as a chat task: `from zrb.llm.orchestration.resumed_session import create_resumed_chat_task` (a third unit of the orchestration layer: it names `task/`, `subagent/` names it, and neither package names the other).
- Run one sub-agent turn (the delegate tool and a live-session continuation both do): `from zrb.llm.contracts.shared.subagent_turn import SubAgentTurn, run_subagent_turn`.
- Multimodal helper: `from zrb.llm.capabilities.tool.multimodal_describe import ...`.

Key units (one-liners)

- L0: `shared/` (the vocabulary every other package speaks: the ambient state, the three seams — `agent_runner.py`, `delegation_api.py`, `in_flight_work.py` — the tool registry, the message shapes), the contracts a lower layer must name — those live under `contracts/` (`contracts/ui/`, `contracts/shared/`), because a module is scored by the directory it sits in and not by its filename: `ui/any_ui/__init__.py` scores L4, beside the UI that answers it — `ui/fallback` (the floor inside the UI package), and the `config`, `memory` and `util` packages.
- L0 too: `shared/prompt_text.py` reads a prompt section by name and fills its placeholders — the lookup a tool needs to prompt its own small agent, kept out of `prompt/` so the two packages do not import each other. Its section files are in `shared/markdown/`.
- L1: `capabilities/` — the eleven units a run uses but does not decide: tool (callable functions), tool_call (rendering, untrusted data), prompt (compose), hook (lifecycle), permission/approval/sandbox, history_manager, skill, lsp, snapshot.
- L2: `engine/` — agent (the run loop and the built-in tool seed) and summarizer.
- L3: `orchestration/` — task (LLMChatTask), subagent (personas/live sessions), common_tools (host glue), custom_command, resumed_session.
- L4: `presentation/ui` (terminal/web), and the media and page-input units beside it — `presentation/speech`, `presentation/dictation`, `presentation/camera`, `presentation/screenshot`, `presentation/voice`, `presentation/emotion`, `presentation/typed/`.

Change map (do this → open this)

- Build/run agent from a tool: `src/zrb/llm/contracts/shared/agent_runner.py`.
- Delegate without importing subagent: `src/zrb/llm/contracts/shared/delegation_api.py`.
- Resume a sub-agent session without importing the chat task: `src/zrb/llm/orchestration/resumed_session.py`.
- Add a tool: `src/zrb/llm/capabilities/tool/<family>.py` and register via `agent/tool_seed.py`.
- Change the agent loop: `src/zrb/llm/engine/agent/run/execution.py` (the `run_agent` entry point is `src/zrb/llm/engine/agent/run/runner.py`).
- Change the prompt: `src/zrb/llm/capabilities/prompt/manager.py`.
- Persist/compact history: `src/zrb/llm/capabilities/history_manager/*` and `src/zrb/llm/engine/summarizer/*`.
- UI behaviour: `src/zrb/llm/presentation/ui/*` and `src/zrb/llm/presentation/ui/fallback/*`.

Guards and tests

- Architecture layers/edges: `test/architecture/test_llm_layering_ratchet.py`.
- Circular import allowlist: `test/architecture/test_circular_import_allowlist.py`.
- Extension-point naming (Any*): `test/architecture/test_boundaries.py`.
