"""The built-in tool surface, and the seed that carries it to `tool_registry`.

`apply_common_tools` hands a host what zrb ships; the set itself is written
down here, and importing this module installs it as `tool_registry`'s lazy
seed. It sits in the engine package because that is the lowest layer that may
name every tool it lists — `tool/`, `lsp/` and `agent/types.py` are all at or
below it — while its callers are exactly the layers above: a host building an
agent, and the agent hook resolving a hook's `tools:`.

The seed stays lazy. The built-ins import `pydantic_ai`, so nothing here
resolves until a host builds an agent; `import zrb` must not pay for that.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.contracts.shared.ambient_state import get_interactive_mode
from zrb.llm.contracts.shared.tool_registry import ToolLike, ToolSeed, tool_registry
from zrb.llm.contracts.util.git import is_inside_git_dir
from zrb.util.string.conversion import to_boolean

if TYPE_CHECKING:
    from zrb.context.any_context import AnyContext

# The two LSP tools that are not plain reads: rename changes the workspace, and
# workspace symbols duplicates Grep on a repository the agent can already search.
_DEFERRED_LSP_TOOL_NAMES = frozenset({"LspRenameSymbol", "LspGetWorkspaceSymbols"})


def seed_default_tools() -> ToolSeed:
    """The built-in tool content: (tools, tool_factories, toolset_factories).

    A new tool under `llm/capabilities/tool/` tags itself where it is defined — `tag(...)`
    with its `Capability` — and is exported and appended here. A tool also
    reaches an agent by reference (`LLMTask(tools=[read_file])`), and that path
    never resolves this registry: only the tag on the tool itself says what it
    may touch. Without one the sandbox write-checks every path it names.
    """
    # Imported from source modules, not the ``zrb.llm.capabilities.tool`` re-export: that
    # loads ``delegate.py`` -> ``SubAgentManager``, which re-enters this function.
    # lazy: zrb internal (heavy via transitive)
    # lazy: zrb internal (heavy via transitive) — the LSP client stack
    from zrb.llm.capabilities.lsp.configs import detect_available_lsp_servers
    from zrb.llm.capabilities.lsp.tools import create_lsp_tools

    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.code import analyze_code
    from zrb.llm.capabilities.tool.delegate.worktree import (
        enter_worktree,
        exit_worktree,
        list_worktrees,
    )
    from zrb.llm.capabilities.tool.file import (
        analyze_file,
        glob_files,
        list_files,
        move_file,
        read_file,
        remove_file,
        replace_in_file,
        search_files,
        write_file,
    )
    from zrb.llm.capabilities.tool.goal import create_goal_tools
    from zrb.llm.capabilities.tool.plan import get_todos, write_todos
    from zrb.llm.capabilities.tool.shell import run_shell_command
    from zrb.llm.capabilities.tool.web import open_web_page, search_internet
    from zrb.llm.engine.agent.types import Tool

    # Only when a language server is on $PATH (no server is started).
    lsp_tools = create_lsp_tools() if detect_available_lsp_servers() else []
    visible_lsp_tools = [
        _fn for _fn in lsp_tools if _fn.__name__ not in _DEFERRED_LSP_TOOL_NAMES
    ]
    deferred_lsp_tools = [
        Tool(_fn, defer_loading=True)
        for _fn in lsp_tools
        if _fn.__name__ in _DEFERRED_LSP_TOOL_NAMES
    ]
    # Only inside a git repo (judged from the startup cwd).
    worktree_tools: list[Callable] = (
        [enter_worktree, exit_worktree, list_worktrees] if is_inside_git_dir() else []
    )
    # Visible, not deferred: a deferred tool is invisible until the model thinks
    # to search for it, and a tool nobody thinks to search for is never used.
    # The worktree tools sit inside the git gate, so a non-repo session still
    # pays nothing.
    plan_tools: list[Callable] = [write_todos, get_todos]
    # Visible like the todo tools, and for the same reason: a contract the model
    # cannot see is one it never writes down, and the finish nudge's refusal
    # names `UpdateGoal` in the turn it must answer.
    goal_tools: list[Callable] = create_goal_tools()

    tools: list[ToolLike] = [
        run_shell_command,
        list_files,
        glob_files,
        read_file,
        write_file,
        replace_in_file,
        search_files,
        remove_file,
        move_file,
        search_internet,
        open_web_page,
        # AnalyzeFile competes with Read on the same question — a whole-file
        # answer — so it ships visible. AnalyzeCode's unscoped pass is the
        # dearest call in this list, and a search keeps it a deliberate one.
        analyze_file,
        Tool(analyze_code, defer_loading=True),
        *worktree_tools,
        *visible_lsp_tools,
        *deferred_lsp_tools,
        *plan_tools,
        *goal_tools,
    ]
    factories, toolset_factories = seed_tool_factories()
    return tools, factories, toolset_factories


def seed_tool_factories() -> tuple[list, list]:
    """The per-run tool factories + toolset factories of the built-in seed."""
    # lazy: zrb internal (heavy via transitive)
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.ask import ask_user_question
    from zrb.llm.capabilities.tool.mcp import load_mcp_config
    from zrb.llm.capabilities.tool.memory import forget, remember, search_memory
    from zrb.llm.capabilities.tool.plan.mode import enter_plan_mode, exit_plan_mode
    from zrb.llm.capabilities.tool.shell.background import create_monitor_process_tool
    from zrb.llm.capabilities.tool.skill import (
        create_activate_skill_tool,
        create_search_skill_tool,
    )
    from zrb.llm.capabilities.tool.web.browser_tools import (
        capture_browser_screenshot,
        click_browser_target,
        get_browser_snapshot,
        navigate_browser,
        type_browser_text,
    )
    from zrb.llm.capabilities.tool.zrb_task import (
        create_list_zrb_task_tool,
        create_run_zrb_task_tool,
    )
    from zrb.llm.engine.agent.spill import read_tool_result
    from zrb.llm.engine.agent.types import Tool

    factories: list["Callable[[AnyContext], Any]"] = [
        # Plan-mode and AskUserQuestion need a human: interactive sessions only.
        # Both are visible, not deferred: the plan-mode line in the live context
        # and the permission gate's own refusal both say "call ExitPlanMode", and
        # a tool named in an instruction the model must obey this round cannot be
        # one search away. They exist only where a person is present, so the two
        # schemas cost nothing in a one-shot run.
        lambda ctx: (
            [
                Tool(enter_plan_mode, defer_loading=False),
                Tool(exit_plan_mode, defer_loading=False),
            ]
            if _resolve_interactive(ctx)
            else []
        ),
        lambda ctx: [ask_user_question] if _resolve_interactive(ctx) else [],
        # A factory so toggling LLM_TOOL_SPILL_ENABLED via /config applies next run.
        lambda ctx: [read_tool_result] if CFG.LLM_TOOL_SPILL_ENABLED else [],
        # Memory: three tools, none deferred. A schema behind `search_tools` asks
        # the model to think of a search before it can search — the step that
        # gets skipped — and a write verb nobody can see is a memory nobody
        # records. `LLM_MEMORY_ENABLED=false` is enforced by these tools'
        # absence: no other store stands behind them.
        lambda ctx: (
            [search_memory, remember, forget] if CFG.LLM_MEMORY_ENABLED else []
        ),
        lambda ctx: Tool(create_list_zrb_task_tool(), defer_loading=True),
        lambda ctx: Tool(create_run_zrb_task_tool(), defer_loading=True),
        lambda ctx: create_activate_skill_tool(),
        # SearchSkill reaches the part of the catalogue the prompt truncates.
        lambda ctx: create_search_skill_tool(),
        # Seeded visible, like `Shell` above: a handle is only worth having to a
        # turn that can read it, and the handle comes from `Shell(background=True)`
        # in that same turn. Deferred, the reader was one `search_tools` round
        # behind the process it was meant to wait on.
        lambda ctx: Tool(create_monitor_process_tool(), defer_loading=False),
        # A browser is a window on the screen and can type into what it is
        # pointed at, so the whole family waits behind one switch. Gated, the
        # five ship visible: a person who asked for a browser wants the model to
        # reach for it, not to search for a schema it never saw.
        lambda ctx: (
            [
                navigate_browser,
                get_browser_snapshot,
                click_browser_target,
                type_browser_text,
                capture_browser_screenshot,
            ]
            if CFG.LLM_BROWSER_ENABLED
            else []
        ),
    ]
    toolset_factories: list["Callable[[AnyContext], Any]"] = [
        # Reloaded per run. The loader honours only a config this process has
        # already loaded, so the reread can never start a file written after it.
        lambda ctx: [toolset.defer_loading() for toolset in load_mcp_config()]
    ]
    return factories, toolset_factories


def _resolve_interactive(ctx: "AnyContext") -> bool:
    """Interactivity from ``ctx.input.interactive``, else the ``interactive_mode`` ContextVar."""
    val = getattr(getattr(ctx, "input", None), "interactive", None)
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return to_boolean(val)
    return get_interactive_mode()


# Importing this module is what installs the built-ins, so a reader anywhere may
# read `tool_registry` and see the surface zrb ships — including an agent hook,
# which runs outside any task run and cannot reach the host glue above it.
tool_registry.set_seed(seed_default_tools)
