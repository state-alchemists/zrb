🔖 [Documentation Home](../README.md) > Architecture > Change Map

# Change Map

Go from an intent or a symptom to the file that decides it. The [tier pages](README.md) teach the system in order; this page skips to the file, so keep it open while you work.

There is one map per question: this page starts from an intent or a symptom, the [Code Map](../contributing/code-map.md) starts from a directory, and the [Feature Index](../contributing/feature-index.md) lists every file of one feature. To add behaviour without changing zrb itself, use [Extending zrb](../extending-zrb.md).

## Table of Contents

- [By intent](#by-intent)
- [By symptom](#by-symptom)
- [How to locate anything else](#how-to-locate-anything-else)
- [The tests that pin behaviour](#the-tests-that-pin-behaviour)
- [Related](#related)

## By intent

| I want to… | Open | Then read |
| --- | --- | --- |
| Add a task type | `src/zrb/task/`, subclassing `BaseTask` | [The Task Model](1-spine/task-model.md) |
| Change how inputs, envs or templated values resolve | `src/zrb/input/`, `src/zrb/env/`, `src/zrb/util/attr.py`, `src/zrb/dot_dict/` | [The Task Model](1-spine/task-model.md) |
| Change how a scaffolded project's files are rewritten | `src/zrb/content_transformer/` | [The Task Model](1-spine/task-model.md) |
| Change how a command line finds a task | `src/zrb/group/group.py`, `src/zrb/runner/cli.py` | [The Task Model](1-spine/task-model.md) |
| Change retries, timeout or readiness | `src/zrb/task/base/execution.py` | [Task Execution](1-spine/task-execution.md) |
| Add or rename a tool | `src/zrb/llm/capabilities/tool/` | [Tools](2-extension-surface/tools.md) |
| Change what the terminal shows | `src/zrb/llm/presentation/ui/default/` | [UI](2-extension-surface/ui.md) |
| Add a channel that is not the terminal (a bot, another front end) | `src/zrb/llm/presentation/ui/assembly.py` (`assemble_ui`), against `AnyUI` in `src/zrb/llm/presentation/ui/any_ui/__init__.py`; the web chat's channel is `src/zrb/runner/chat/http_ui.py`. `presentation/ui/default/` is the prompt_toolkit TUI only | [UI](2-extension-surface/ui.md) |
| Find where one conversation is made | `src/zrb/llm/presentation/ui/base/ui.py` (`BaseUI.__init__`: the conversation's name and its history manager), built by `assemble_ui`; in web chat, `src/zrb/runner/chat/chat_session.py` (`ChatSession`). `src/zrb/session/` is a DAG run, not a conversation | [Glossary](../contributing/glossary.md) |
| Build/run an agent from a tool or hook | `src/zrb/llm/contracts/shared/agent_runner.py` | [Tools](2-extension-surface/tools.md) |
| Use delegation from a tool without importing subagent | `src/zrb/llm/contracts/shared/delegation_api.py` | [Sub-agents](2-extension-surface/sub-agents.md) |
| Resume a delegated session as a chat task | `src/zrb/llm/orchestration/resumed_session.py` | [Sub-agents](2-extension-surface/sub-agents.md) |
| Describe image/audio for a text-only model | `src/zrb/llm/capabilities/tool/multimodal_describe.py` | [Tools](2-extension-surface/tools.md) |
| Change the system prompt or a mandate | `src/zrb/llm/capabilities/prompt/manager.py` | [Prompts](2-extension-surface/prompts.md) |
| Add a hook point, or change matching | `src/zrb/llm/capabilities/hook/manager/manager.py` | [Hooks](2-extension-surface/hooks.md) |
| Change what a hook's result does to the turn (block, stop, `additionalContext`) | `src/zrb/llm/engine/agent/run/runner.py` (`_run_startup_hooks`), `src/zrb/llm/engine/agent/run/hook_result_extractor.py`. The manager only runs hooks; the engine applies what they return | [Hooks](2-extension-surface/hooks.md) |
| Change the memory reviewer, its batching, or recall | `src/zrb/llm/capabilities/hook/builtin/memory_reviewer.py`, `memory_review_batch.py`, `memory_review_claims.py`, `memory_review_turn.py`, `memory_review_queue.py`, `memory_recall.py`. The store itself is `src/zrb/llm/contracts/memory/` | [Memory spec](../technical-specs/llm-memory.md) |
| Add a config knob | `src/zrb/config/mixins/` | [Config](2-extension-surface/config.md) |
| Change what a sub-agent inherits | `src/zrb/llm/engine/agent/run/authority_snapshot.py` | [Sub-agents](2-extension-surface/sub-agents.md) |
| Add an HTTP route or a page | `src/zrb/runner/web_route/` | [Web Requests](3-peripheral-flow/web-requests.md) |
| Change a web chat conversation's lifecycle (a message's run, `Idle`, release) | `src/zrb/runner/chat/chat_session_runner.py`, `src/zrb/runner/chat/chat_session_manager.py`, `src/zrb/runner/chat/chat_session_quiet.py`; the chat routes are `src/zrb/runner/chat/chat_api_route.py`, not `web_route/` | [Web Requests](3-peripheral-flow/web-requests.md) |
| Change what the model may touch | `src/zrb/llm/capabilities/permission/`, `src/zrb/llm/capabilities/sandbox/` | [Sandbox Enforcement](3-peripheral-flow/sandbox-enforcement.md) |
| Change the agent loop itself | `src/zrb/llm/engine/agent/run/execution.py` (`run_execution_loop`: the loop that decides whether to go another round, with `completion.py` and `session_extension.py`); `runner.py` sets the turn up before it | [The LLM Turn](1-spine/llm-turn.md) |
| Change history persistence or summarization | `src/zrb/llm/capabilities/history_manager/`, `src/zrb/llm/engine/summarizer/` | [History & Compaction](3-peripheral-flow/history-and-compaction.md) |
| Add a section to the `<live-context>` block | Built in `src/zrb/llm/capabilities/prompt/live_context/`; appended and split in `src/zrb/llm/contracts/util/live_context_block.py`. Two readers parse its text and must learn a new section: the git baseline in `context_git.py` and `_CONTAINER_TAGS` in `src/zrb/llm/contracts/memory/channel_guard.py` | [Prompts](2-extension-surface/prompts.md) |
| Change how skills are found or activated, or add a slash command | `src/zrb/llm/capabilities/skill/`, `src/zrb/llm/orchestration/custom_command/` | [Skills & Commands](2-extension-surface/skills-and-commands.md) |
| Change how a model name becomes a model, or the rate limits | `src/zrb/llm/contracts/config/model_resolver.py`, `src/zrb/llm/contracts/config/limiter.py` | [The LLM Turn](1-spine/llm-turn.md) |
| Change how chat sessions message each other | `src/zrb/llm/capabilities/session_message/`, `src/zrb/llm/capabilities/tool/session_message.py` | [Session messaging](../agent/session-messaging.md) |
| Add a speech or dictation backend | `src/zrb/llm/presentation/voice/`, `src/zrb/llm/presentation/dictation/backend/`, `src/zrb/llm/presentation/speech/backend/` | [Voice on Pipecat](3-peripheral-flow/voice-on-pipecat.md) |

## By symptom

These are the ones whose cause is not where the symptom appears.

| The symptom | What is usually happening | Start at |
| --- | --- | --- |
| A task's action "returns" `None` although it did work | The task has readiness checks, so the action was deferred; the result arrives through `wait_deferred`, not the return value | [Task Execution](1-spine/task-execution.md) |
| Two upstreams ran the same action twice | `mark_as_started` did not precede the first suspension point, so both passed the `is_started` gate | `src/zrb/task/base/execution.py` |
| A successor never runs although the task finished | The successor waits for *ready*, not *completed*, and a readiness check did not pass | [Task Execution](1-spine/task-execution.md) |
| A tool ran without asking | The ruleset answered `allow`, or a higher-priority auto-approve policy did — the approval channel is never consulted for `allow` | [Tool Call & Approval](3-peripheral-flow/tool-call-approval.md) |
| A tool was denied with no prompt shown | A non-interactive run denies an approval-gated call rather than blocking for input | [Tool Call & Approval](3-peripheral-flow/tool-call-approval.md) |
| The model cannot see a file it should | `sandbox_gate` blocked it at the execution chokepoint, which is a separate check from approval | [Sandbox Enforcement](3-peripheral-flow/sandbox-enforcement.md) |
| A tool the model called is not in the tool list | The name resolved differently: check `canonical_tool_name` and `resolve_tools_by_name`, and whether the tool loads eagerly or by name | [Tools](2-extension-surface/tools.md) |
| Nothing appears in the terminal | The run has no UI, or a child run inherited one that buffers instead of printing | [UI](2-extension-surface/ui.md) |
| A `{...}` in a command runs verbatim instead of being filled in | A plain string is a literal; only a `Tpl` is rendered | [The Task Model](1-spine/task-model.md) |
| A task in `zrb_init.py` does not show up as a command | It was declared but never registered, or another task took its alias; zrb prints a diagnostic at startup | [The Task Model](1-spine/task-model.md) |
| A project skill is ignored | Check whether a skill of the same name is found elsewhere, and the `CFG.LLM_SKILLS` allowlist | [Skills & Commands](2-extension-surface/skills-and-commands.md) |
| A hook never fires | The event type did not match, or the hook came from a skill whose frontmatter was not picked up | [Hooks](2-extension-surface/hooks.md) |
| An edited mandate has no effect | The prompt was resolved from a different layer — local prompt dir before packaged files | [Prompts](2-extension-surface/prompts.md) |
| A config value is ignored | The value was read before it was set, or the resolution order picked a different layer | [Config](2-extension-surface/config.md) |
| A sub-agent kept permissions it should not have had | Its authority was snapshotted at delegation time, so a later change does not reach it | [Sub-agents](2-extension-surface/sub-agents.md) |
| A diagram renders as broken boxes in the terminal | It is wider than 120 columns, so the renderer compacted it and then word-wrapped it mid-line | [Architecture](README.md) → *Editing these pages* |

## How to locate anything else

Search patterns that pay off in this codebase, in rough order of usefulness.

| To find | Search |
| --- | --- |
| Who calls a class | `rg -n 'ClassName' src/zrb --glob '*.py'` |
| Where a config knob is read | `rg -n 'NAME_OF_KNOB' src/zrb` |
| A tool's implementation | `rg -n '__name__ = "ToolName"' src/zrb/llm/capabilities/tool` |
| Which ADR owns a decision | `rg -ln 'the concept' docs/adr/` |
| The test that pins a behaviour | `rg -n 'the behaviour' test/` |
| Where a task type is declared | `rg -n 'class .*BaseTask' src/zrb` |
| Which page documents a module | `rg -ln 'src/zrb/llm/capabilities/hook' docs/architecture/` |

`AGENTS.md` is the entry point for a change: it names the rules and points at the page that owns each one. The package layout is in [Code Map](../contributing/code-map.md), and the rules are in [Coding Conventions](../contributing/coding-conventions.md) and [Framework Conventions](../contributing/framework-conventions.md). When this page and those pages disagree, the owning page wins, and the disagreement is a bug worth fixing here.

## The tests that pin behaviour

Read the test before changing an area; it is the precise statement of what the code must keep doing.

| Command | What it guards |
| --- | --- |
| `./zrb-test.sh ratchet` | Every architecture and doc guard: this section's shape, its diagrams, and that every path, name and link it mentions still exists |
| `./zrb-test.sh [path]` | One file, directory or `file::test`, without pyright or the coverage floor |
| `./zrb-test.sh` | The full gate: flake8, format check, pyright, pytest and coverage ≥ 95% |

A ratchet that fails on new code (test file size, broad `except`, private access from tests, complexity) names its rule in its docstring; the usual fix for each is in the table under [Maintainer Guide → Running Tests](../contributing/maintainer-guide.md#running-tests).

## Related

- [Architecture](README.md): the tier index, the context and the reading paths
- [The System](0-system/system.md): the parts and the rules that hold everywhere
- [Code Map](../contributing/code-map.md): the same tree, by directory
- [Feature Index](../contributing/feature-index.md): every file of one feature across layers
- [Framework Conventions](../contributing/framework-conventions.md): the enforced code rules
- [Coding Conventions](../contributing/coding-conventions.md): style, naming, imports, tests and docs
- [Extending zrb](../extending-zrb.md): the user-facing side of these extension points

---

🔖 [Documentation Home](../README.md) > Architecture > Change Map
