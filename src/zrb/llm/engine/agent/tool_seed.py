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

_ToolFactory = Callable[["AnyContext"], Any]

# Rename changes the workspace; workspace symbols duplicates Grep.
_DEFERRED_LSP_TOOL_NAMES = frozenset({"LspRenameSymbol", "LspGetWorkspaceSymbols"})


def seed_default_tools() -> ToolSeed:
    """The built-in tool content: (tools, tool_factories, toolset_factories).

    A new tool under `llm/capabilities/tool/` tags itself where it is defined — `tag(...)`
    with its `Capability` — and is exported and appended here. A tool also
    reaches an agent by reference (`LLMTask(tools=[read_file])`), and that path
    never resolves this registry: only the tag on the tool itself says what it
    may touch. Without one the sandbox write-checks every path it names.
    """
    tools: list[ToolLike] = [
        *_create_core_tools(),
        *_create_worktree_tools(),
        *_create_lsp_tools(),
        *_create_plan_tools(),
        *_create_goal_tools(),
    ]
    factories, toolset_factories = seed_tool_factories()
    return tools, factories, toolset_factories


def seed_tool_factories() -> tuple[list, list]:
    """The per-run tool factories + toolset factories of the built-in seed."""
    factories: list[_ToolFactory] = [
        *_create_plan_mode_factories(),
        *_create_spill_factories(),
        *_create_memory_factories(),
        *_create_zrb_task_factories(),
        *_create_skill_factories(),
        *_create_monitor_factories(),
        *_create_browser_factories(),
    ]
    return factories, _create_toolset_factories()


# The tool modules are imported from their source files, not the
# `zrb.llm.capabilities.tool` re-export: that loads `delegate.py` ->
# `SubAgentManager`, which re-enters `seed_default_tools`.


def _create_core_tools() -> list[ToolLike]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.code import analyze_code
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
    from zrb.llm.capabilities.tool.shell import run_shell_command
    from zrb.llm.capabilities.tool.transcript import search_transcript
    from zrb.llm.capabilities.tool.web import open_web_page, search_internet
    from zrb.llm.contracts.types import Tool

    return [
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
        # Both spend a second model call on a question `Grep` and `Read` usually
        # answer, and neither is a step of every turn. Deferred, they are one
        # search away, and `Read`'s truncation header names `AnalyzeFile` at the
        # moment it helps: a question across more of a file than the cap shows.
        # `AnalyzeCode`'s unscoped repository pass is the dearest call here, so
        # naming the question first is the point.
        Tool(analyze_file, defer_loading=True),
        Tool(analyze_code, defer_loading=True),
        # Deferred: reading the conversation record is a lookup a turn reaches for
        # when the derived store does not hold the answer, not a step of every turn.
        Tool(search_transcript, defer_loading=True),
    ]


def _create_worktree_tools() -> list[ToolLike]:
    if not is_inside_git_dir():
        return []
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.delegate.worktree import (
        enter_worktree,
        exit_worktree,
        list_worktrees,
    )

    return [enter_worktree, exit_worktree, list_worktrees]


def _create_lsp_tools() -> list[ToolLike]:
    # lazy: zrb internal (heavy via transitive) — the LSP client stack
    from zrb.llm.capabilities.lsp.configs import detect_available_lsp_servers
    from zrb.llm.capabilities.lsp.tools import create_lsp_tools

    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.contracts.types import Tool

    if not detect_available_lsp_servers():
        return []
    lsp_tools = create_lsp_tools()
    visible = [fn for fn in lsp_tools if fn.__name__ not in _DEFERRED_LSP_TOOL_NAMES]
    deferred = [
        Tool(fn, defer_loading=True)
        for fn in lsp_tools
        if fn.__name__ in _DEFERRED_LSP_TOOL_NAMES
    ]
    return [*visible, *deferred]


def _create_plan_tools() -> list[ToolLike]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.plan import get_todos, write_todos

    # Visible: a deferred tool nobody thinks to search for is never used.
    return [write_todos, get_todos]


def _create_goal_tools() -> list[ToolLike]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.goal import create_goal_tools

    # Visible: the finish nudge's refusal names `UpdateGoal` in the turn it
    # must answer.
    return create_goal_tools()


def _create_plan_mode_factories() -> list[_ToolFactory]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.ask import ask_user_question
    from zrb.llm.capabilities.tool.plan.mode import enter_plan_mode, exit_plan_mode
    from zrb.llm.contracts.types import Tool

    # Both need a human, so interactive sessions only. Visible, not deferred:
    # the plan-mode context line and the permission gate's refusal both say
    # "call ExitPlanMode", which cannot be one search away.
    return [
        lambda ctx: (
            [
                Tool(enter_plan_mode, defer_loading=False),
                Tool(exit_plan_mode, defer_loading=False),
            ]
            if _is_interactive(ctx)
            else []
        ),
        lambda ctx: [ask_user_question] if _is_interactive(ctx) else [],
    ]


def _create_spill_factories() -> list[_ToolFactory]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.engine.agent.spill import read_tool_result

    # A factory so toggling LLM_TOOL_SPILL_ENABLED via /config applies next run.
    return [lambda ctx: [read_tool_result] if CFG.LLM_TOOL_SPILL_ENABLED else []]


def _create_memory_factories() -> list[_ToolFactory]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.memory import forget, remember, search_memory

    # Visible: a write verb nobody can see is a memory nobody records.
    # `LLM_MEMORY_ENABLED=false` is enforced by these tools' absence.
    return [
        lambda ctx: (
            [search_memory, remember, forget] if CFG.LLM_MEMORY_ENABLED else []
        )
    ]


def _create_zrb_task_factories() -> list[_ToolFactory]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.zrb_task import (
        create_list_zrb_task_tool,
        create_run_zrb_task_tool,
    )
    from zrb.llm.contracts.types import Tool

    return [
        lambda ctx: Tool(create_list_zrb_task_tool(), defer_loading=True),
        lambda ctx: Tool(create_run_zrb_task_tool(), defer_loading=True),
    ]


def _create_skill_factories() -> list[_ToolFactory]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.skill import (
        create_activate_skill_tool,
        create_search_skill_tool,
    )

    # SearchSkill reaches the part of the catalogue the prompt truncates.
    return [
        lambda ctx: create_activate_skill_tool(),
        lambda ctx: create_search_skill_tool(),
    ]


def _create_monitor_factories() -> list[_ToolFactory]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.shell.background import create_monitor_process_tool
    from zrb.llm.contracts.types import Tool

    # Visible: the handle comes from `Shell(background=True)` in the same turn,
    # and a deferred reader sits one `search_tools` round behind the process.
    return [lambda ctx: Tool(create_monitor_process_tool(), defer_loading=False)]


def _create_browser_factories() -> list[_ToolFactory]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.web.browser_tools import (
        capture_browser_screenshot,
        click_browser_target,
        get_browser_snapshot,
        navigate_browser,
        type_browser_text,
    )

    # A browser can type into what it is pointed at, so the family waits behind
    # one switch; once enabled the five ship visible.
    return [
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
        )
    ]


def _create_toolset_factories() -> list[_ToolFactory]:
    # lazy: zrb.llm.capabilities.tool.* transitively load pydantic_ai
    from zrb.llm.capabilities.tool.mcp import load_mcp_config

    # Reloaded per run; the loader honours only a config this process already
    # loaded, so the reread never starts a file written after it.
    return [lambda ctx: [toolset.defer_loading() for toolset in load_mcp_config()]]


def _is_interactive(ctx: "AnyContext") -> bool:
    """Read `ctx.input.interactive`, else the `interactive_mode` ContextVar."""
    val = getattr(getattr(ctx, "input", None), "interactive", None)
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return to_boolean(val)
    return get_interactive_mode()


# Importing this module installs the built-ins, so an agent hook, which runs
# outside any task run, still sees the surface zrb ships.
tool_registry.set_seed(seed_default_tools)
