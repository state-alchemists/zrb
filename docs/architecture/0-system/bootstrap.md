🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > Bootstrap

# Bootstrap

> **Tier 0 · System** · Code: `src/zrb/__main__.py`, `src/zrb/builtin/llm/` · Read first: [The System](system.md)

Between typing `zrb llm chat` and the first model request, zrb wires itself in a fixed order, and part of that wiring happens as a side effect of importing a module. The one idea to take away: every import-time registration is on a list, and the list is a test, so a new one cannot appear without a reviewer seeing it.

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

- **A lower layer cannot import the higher one that fills its seam.** `zrb.llm` is five layers and an arrow points only down, yet a tool must reach the sub-agent manager and a hook must reach the agent engine. The filler registers itself into the seam when it loads.
- **A registration at import is invisible.** Nothing at the call site says that the process behaves differently once the module is imported, and a second registration into the same seam silently replaces the first.
- **Startup is paid by every command.** `zrb --help` must not load the agent stack, so the chat task is a stand-in until a command line addresses it, and what runs at import has to be cheap and order-independent.
- **User code runs in the middle.** `zrb_init.py` loads after the built-ins are imported and before the chosen task is, so a setting or a customization must not be frozen before it gets its turn.

### Principles

1. **Register where the thing is built, and only if it cannot wait.** A seam is filled in the module that owns what it points at, at module level, because a lower layer may not import that module. A registration that can wait for the function that first needs it waits. → [ADR-0048](../../adr/adr-0048.md)

2. **Seams import nothing from zrb at runtime.** A seam module is half-built at the moment its filler registers, so it carries no runtime import of `zrb`; every name it takes sits under `TYPE_CHECKING`. → [ADR-0048](../../adr/adr-0048.md)

3. **Defer the heavy and the configurable.** The chat task is a `LazyTask` stand-in resolved on dispatch, a tool seed materializes on first read, and a setting is read when used. None of them is frozen by an import. → [ADR-0042](../../adr/adr-0042.md), [ADR-0043](../../adr/adr-0043.md)

4. **One canonical instance per registry, registered once.** The root group, the tool registry, the hook manager and the sub-agent manager are singletons registered at the place they are built. → [ADR-0197](../../adr/adr-0197.md)

### Invariants

| Must stay true | If it breaks | Pinned by |
| --- | --- | --- |
| Every module-level registration (`register_*`, `atexit.register`, `set_seed`, `set_root_group`, `apply_common_tools`) is named, with its count and its reason; a removed one leaves the list | A registration appears or vanishes with no reviewer seeing it, and a second one silently replaces the first | `test/architecture/test_import_time_registrations.py` |
| This page names every module that registers | The timeline stops being the whole truth | `test/architecture/test_import_time_registrations.py::test_the_bootstrap_page_names_every_registering_module` |
| A seam module imports nothing from `zrb` at runtime | A circular import, in the one import order that triggers it | `test/architecture/test_seam_module_imports.py` |
| Importing the built-ins loads no `zrb.llm` module, and the CLI still lists the chat task | Every command, `--help` included, pays for the agent stack; or `llm chat` leaves `--help` | `test/architecture/test_builtin_lazy_llm_task.py::test_importing_the_builtins_loads_no_llm_module` |
| The `zrb` entry point registers every built-in task on `cli` before any init source loads | A shipped task silently disappears from `zrb` | `test/architecture/test_facade_import_cost.py::test_the_entry_point_registers_every_builtin_task` |
| No `CFG.X` is read at import time | A value in `zrb_init.py` is silently ignored | `test/architecture/test_deferred_config_reads.py::test_no_cfg_read_happens_at_import_time` |
| A read of the tool registry before the seed arrives does not freeze the seed out | An agent hook that fires before the first task run runs with no built-in tools | `test/llm/contracts/shared/test_tool_registry.py::test_a_read_before_the_seed_arrives_does_not_freeze_it` |
| The built-in hook factories seeded on every `HookManager`: `memory-reviewer`, `memory-recall`, `memory-cue`, `memory-week`, `finish-nudge`, `skill-frontmatter`, in that order | A per-run manager loses the memory, recall, cue, week-note, finish-nudge or skill hooks, or runs them in another order | `test/llm/capabilities/hook/builtin/test_builtin_hook_factories.py::test_the_builtin_hook_factories_are_these_in_this_order` |

## Realization

### The parts

The startup runs in four stages. Each stage is a different kind of "when": a process, an import, a command line and a turn.

```mermaid
flowchart TD
    Main[zrb.__main__] --> Builtin[zrb.builtin]
    Builtin --> Init[init sources]
    Init --> Cli[Cli.run]
    Cli --> Chat[zrb.builtin.llm.chat]
    Chat --> Exec[ChatExecution.exec_action]
    Exec --> Run[run_agent]
```

| Stage | Where | What happens |
| --- | --- | --- |
| Process | `src/zrb/__main__.py` | Imports `zrb.builtin`, freezes the built-in task ids, then `serve_cli` configures logging, loads the init sources and calls `Cli.run` |
| Registration list | `src/zrb/builtin/__init__.py`, `src/zrb/builtin/llm/deferred.py` | Imports every built-in task, and registers a `LazyTask` stand-in for `llm chat` under `llm` and at the root |
| Dispatch | `src/zrb/group/group.py`, `src/zrb/task/lazy_task.py` | `Group.extract_node` resolves the stand-in, which imports `src/zrb/builtin/llm/chat.py` and runs its module-level setup |
| Session and turn | `src/zrb/llm/orchestration/task/chat/execution.py`, `src/zrb/llm/engine/agent/run/runner.py` | `ChatExecution.exec_action` resolves tools and builds the session; `run_agent` runs one turn |

**The import-time registrations.** Each row is one entry of `REGISTRATIONS` in `test/architecture/test_import_time_registrations.py`. A seam is a module in `llm/contracts/` (layer 0) that a lower layer calls, and the module named in the Where column fills it when it is imported. The last column names a test that pins the seam or exercises the behavior; `—` means none does, and the guard above still pins that the registration exists.

| Registration | Where (the filler) | Wires | Test that exercises it |
| --- | --- | --- | --- |
| `register_agent_runner` | `src/zrb/llm/engine/agent/__init__.py` | The engine, for callers that may not import it | `test/architecture/test_seam_module_imports.py` |
| `register_agent_hook_builder` | `src/zrb/llm/engine/agent/hook_agent.py` | The `HookType.AGENT` builder, for the hook package | `test/llm/capabilities/hook/manager/test_manager_hook_types.py::TestHookManagerHookTypes::test_an_agent_hook_hands_its_registered_name_to_the_builder` |
| `register_subagent_manager` | `src/zrb/llm/orchestration/subagent/manager/manager.py` | The sub-agent manager, for layer-0 tools | `test/architecture/test_seam_module_imports.py` |
| `register_live_session_registry`, `register_start_titling` | `src/zrb/llm/orchestration/subagent/live_session.py` | Live sub-agent sessions and their titling, for layer-0 tools | `test/llm/orchestration/subagent/test_live_session_naming.py` |
| `register_in_flight_checker`, `register_unread_handle_probe` | `src/zrb/llm/capabilities/tool/shell/background/registry.py` | Whether a background shell is live, and which finished ones nobody read | `test/llm/contracts/shared/test_in_flight_work.py` |
| `register_in_flight_checker` | `src/zrb/llm/capabilities/tool/delegate/background.py` | Whether a background delegation is live | `test/llm/contracts/shared/test_in_flight_work.py` |
| `register_open_todo_probe` | `src/zrb/llm/capabilities/tool/plan/todo.py` | The session's open todos, for the finish nudge | `test/llm/contracts/shared/test_in_flight_work.py` |
| `register_always_auto_approve` | `src/zrb/llm/capabilities/tool/ask.py` | `AskUserQuestion` never prompts for approval | `test/llm/capabilities/tool_call/test_always_approve.py::test_ask_user_question_self_registers_on_import` |
| `register_ui_combiner`, `register_ui_main_getter` | `src/zrb/llm/presentation/ui/multi/multi_ui.py` | `MultiUI` construction and unwrapping, for the layer-0 UI resolver | `test/llm/engine/agent/run/test_setup_ui_fallback.py::test_several_uis_without_the_presentation_package_explain_themselves` |
| `register_default_interactive_runner` | `src/zrb/llm/presentation/ui/fallback/interactive_runner.py` | The interactive session runner, as a stand-in that loads the session UI when a session starts; `task/chat/running.py` imports it, so every chat task has one, and a runner the application registered first is kept | `test/llm/presentation/ui/fallback/test_interactive_runner.py::test_a_chat_task_has_a_runner_without_the_chat_command_or_the_ui` |
| `register_load_error_printer` | `src/zrb/context/any_context.py` | How a failed init source is printed (through `zrb_print`) | — |
| `set_root_group` | `src/zrb/runner/cli.py` | The tree the task tools walk | `test/group/test_root_group.py::test_the_cli_registers_its_singleton_when_it_loads` |
| `tool_registry.set_seed` | `src/zrb/llm/engine/agent/tool_seed.py` | The lazy built-in tool set; it materializes on first read | `test/llm/contracts/shared/test_tool_registry.py::test_set_seed_installs_lazy_default` |
| `apply_common_tools` | `src/zrb/builtin/llm/chat.py`, `src/zrb/llm/orchestration/subagent/manager/manager.py` | The shared tool providers on each host, and the default auto-approvals process-wide; storage only | `test/llm/orchestration/test_common_tools.py::test_apply_stores_providers_without_resolving_anything` |
| `atexit.register` | `src/zrb/llm/capabilities/hook/execution/executor.py` | Never block interpreter exit on an in-flight hook | `test/llm/capabilities/hook/execution/test_executor.py::test_a_cancelled_hook_cannot_hold_interpreter_exit` |
| `atexit.register` | `src/zrb/llm/capabilities/lsp/manager/manager.py` | Kill language servers at exit; the loop may already be closed | `test/llm/capabilities/lsp/manager/test_manager_singleton.py::TestLspManagerLifecycle::test_force_kill_all_skips_already_exited_server` |
| `atexit.register` | `src/zrb/llm/capabilities/tool/shell/background/registry.py` | Kill background shell processes the session did not stop | `test/llm/capabilities/tool/shell/test_shell_background.py::test_force_kill_all_kills_real_process` |
| `atexit.register` | `src/zrb/llm/capabilities/tool/web/browser_session.py` | Close the process's one browser session | — |

Two kinds of wiring look like registrations and are not on that list. The built-in hook factories are the ordered, named tuple `BUILTIN_HOOK_FACTORIES` (`src/zrb/llm/capabilities/hook/builtin/__init__.py`, pinned by the test in the table above), copied into each manager by `HookManager.__init__` and run on the first `execute_hooks` of each manager (`src/zrb/llm/capabilities/hook/manager/manager.py`); a `reload()` clears the registry and runs them again, so nothing registers twice, so a fresh per-run manager gets them too; the process-wide `hook_manager` singleton is constructed at import, but its factories still wait for the first hook event. The chat task's own setup in `src/zrb/builtin/llm/chat.py` (`append_tool_factory`, `prepend_tool_policy`, the `enable_*` features, `append_custom_command`, `mark_builtin_task`, `add_task`) configures one task object, not a seam, and `test/builtin/test_registration_completeness.py::test_every_task_module_on_disk_is_wired_into_the_cli` pins that every built-in module is wired into the CLI.

### How it runs

1. **Process.** The console script runs `src/zrb/__main__.py`, whose first import is `zrb.builtin`: it registers the built-in tasks on the process-wide `cli` tree, so it must precede every init source. That import also loads `src/zrb/runner/cli.py`, which calls `set_root_group(cli)` as it builds the tree. Then `snapshot_builtin_task_ids(cli)` freezes which tasks are built-ins, and `serve_cli()` runs.

2. **The registration list.** `src/zrb/builtin/__init__.py` imports every built-in task module. `llm_chat` is the exception: `import zrb.builtin.llm.deferred` builds a `LazyTask` carrying only the name and description, and adds it to `llm_group` and to `cli`. No `zrb.llm` module has loaded, which is why `zrb --help` stays cheap.

3. **Init sources.** `serve_cli()` configures logging, installs the SIGTERM handler, then loads each init module and script, `zrb_init.py` among them, reporting a failure at the line in the user's code. A customization of the chat task goes through `llm_chat.on_resolve(...)`, which stores a callback instead of importing the real task. Settings are read later, when used.

4. **Dispatch.** `cli.run(argv)` calls `Group.extract_node`, which calls `resolve_task` on a `LazyTask` it reaches. `LazyTask.resolve` imports `zrb.builtin.llm.chat`. That import is where the agent stack loads, and with it every import-time registration in the table above fires, each module in its own import order.

5. **Chat module setup.** `src/zrb/builtin/llm/chat.py` builds the `LLMChatTask`, then at module level calls `apply_common_tools(llm_chat)`, adds the delegate and session-message tool factories, the approval policies, the presentation features and the custom commands, and ends with `mark_builtin_task(llm_chat)`, `llm_group.add_task` and `cli.add_task`. `LazyTask.resolve` then runs each stored `on_resolve` callback, and the real task replaces the stand-in.

6. **Session.** The task runs `LLMChatTask._exec_action`, which calls `before_session` (the launch flags) and then `ChatExecution.exec_action` in `src/zrb/llm/orchestration/task/chat/execution.py`. It resolves the tool providers for this run, which materializes the tool seed on first read, and builds the inner `LLMTask`. It then runs interactively through the registered runner, or once.

7. **Turn.** The inner `LLMTask` calls `run_agent` in `src/zrb/llm/engine/agent/run/runner.py`. It binds the run's ambient state first, and the first hook event it fires (`SessionStart`, unless hooks are switched off) is what makes the run's `HookManager` run its built-in hook factories.

### Variations

| Case | Where it is decided | What is different |
| --- | --- | --- |
| Another `zrb` command | `src/zrb/builtin/__init__.py` | The chat task is never resolved, so no `zrb.llm` registration fires; `set_root_group` and `register_load_error_printer` still do, since every command loads `cli` and the context module |
| The web chat page | `src/zrb/runner/chat/chat_api_route.py` | The chat route finds the task with `extract_node(["llm", "chat"])`, so the stand-in resolves, and the registrations fire, when the route first needs it |
| `zrb llm chat` from `zrb_init.py` | `src/zrb/builtin/llm/deferred.py` | `from zrb.builtin.llm.deferred import llm_chat` keeps the stand-in; `from zrb.builtin import llm_chat` resolves it and pays the import at the init source |
| A non-interactive run | `src/zrb/llm/orchestration/task/chat/execution.py` | `exec_action` runs the session once and never calls the registered interactive runner |

### Change it here

| To… | Open | Then run |
| --- | --- | --- |
| Add a seam, or fill one from a higher layer | the seam under `src/zrb/llm/contracts/shared/`, and the filler module's tail | `test/architecture/test_import_time_registrations.py` and `test/architecture/test_seam_module_imports.py` |
| Remove or move an import-time registration | the entry in `REGISTRATIONS` and its row above | `test/architecture/test_import_time_registrations.py` |
| Defer a registration to the function that first needs it | the filler module, then drop its entry | `test/architecture/test_facade_import_cost.py` and `test/architecture/test_builtin_lazy_llm_task.py` |
| Add a built-in task that costs an import | `src/zrb/builtin/__init__.py`, or a `LazyTask` in `src/zrb/builtin/llm/deferred.py` | `test/builtin/test_registration_completeness.py` and `test/architecture/test_builtin_lazy_llm_task.py` |
| Change the built-in hook factories | `BUILTIN_HOOK_FACTORIES` in `src/zrb/llm/capabilities/hook/builtin/__init__.py` | `test/llm/capabilities/hook/builtin/test_builtin_hook_factories.py` |
| Change what a run binds at its start | `run_agent` in `src/zrb/llm/engine/agent/run/runner.py` | `test/llm/engine/agent/run/` |

## See Also

- [The System](system.md) — the parts, and the rules that hold everywhere
- [The LLM Turn](../1-spine/llm-turn.md) — what `run_agent` does once it has started
- [Hooks](../2-extension-surface/hooks.md) — the hook manager the factories seed
- [Tools](../2-extension-surface/tools.md) — the tool seed and the shared tool providers
- [LLM Chat Request Lifecycle](../chat-request-tour.md) — a code tour of one chat message

🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > Bootstrap
