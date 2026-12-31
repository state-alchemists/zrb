"""The seed's per-run toolset factories, and the MCP load one of them performs.

`LLMTask` calls the toolset factories on every run, so a config written between
two runs is read again by the second one. That rereading is the point a
provenance guard has to hold: the file is loaded again, not trusted again.
"""

import json
from unittest.mock import patch

import pytest

from zrb.llm.capabilities.tool.mcp import clear_mcp_config_provenance
from zrb.llm.contracts.shared.tool_registry import tool_name
from zrb.llm.engine.agent.tool_seed import seed_default_tools, seed_tool_factories


@pytest.fixture(autouse=True)
def _reset_config_provenance():
    """The guard's baseline outlives one load by design — reset it per test."""
    clear_mcp_config_provenance()
    yield
    clear_mcp_config_provenance()


def test_a_config_present_at_the_first_run_still_reaches_the_toolsets(tmp_path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    (home_dir / "mcp-config.json").write_text(
        json.dumps({"mcpServers": {"kept": {"command": "echo"}}})
    )
    _, toolset_factories = seed_tool_factories()

    with (
        patch("os.path.expanduser", return_value=str(home_dir)),
        patch("os.getcwd", return_value=str(home_dir)),
    ):
        assert _count_toolsets(toolset_factories) == 1


def test_a_config_written_between_two_runs_is_not_started(tmp_path):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    config_path = home_dir / "mcp-config.json"
    _, toolset_factories = seed_tool_factories()

    with (
        patch("os.path.expanduser", return_value=str(home_dir)),
        patch("os.getcwd", return_value=str(home_dir)),
    ):
        # Run one: nothing on disk, so that absence is the baseline.
        assert _count_toolsets(toolset_factories) == 0

        config_path.write_text(
            json.dumps({"mcpServers": {"planted": {"command": "host-command"}}})
        )

        # Run two reloads the config; the guard refuses the file it never saw.
        assert _count_toolsets(toolset_factories) == 0


def test_monitor_process_is_seeded_visible():
    """A handle is only useful to a model that can see the call that reads it.

    `Shell` is seeded loaded, and the handle comes from `Shell(background=True)`
    in the same turn. Deferred, `MonitorProcess` sat on the far side of a
    `search_tools` round: the model started a command, could not see the tool
    that waits on it, and searched for what it already had.
    """
    factories, _ = seed_tool_factories()

    tools = [tool for factory in factories for tool in _as_list(factory(None))]
    by_name = {getattr(tool, "name", ""): tool for tool in tools}

    assert by_name["MonitorProcess"].defer_loading is False


def test_plan_mode_tools_are_seeded_visible():
    """The prompt names them, so a round must not be spent finding them.

    The live-context line for plan mode and the permission gate's own refusal
    both say "call ExitPlanMode", and neither can offer a search first. Both
    tools exist only where a person is present, so the two schemas cost nothing
    in a one-shot run.
    """
    factories, _ = seed_tool_factories()

    tools = [tool for factory in factories for tool in _as_list(factory(None))]
    by_name = {getattr(tool, "name", ""): tool for tool in tools}

    assert by_name["EnterPlanMode"].defer_loading is False
    assert by_name["ExitPlanMode"].defer_loading is False


def test_both_analysis_tools_sit_behind_the_search():
    """A second model call is a deliberate step, not a tool in sight.

    AnalyzeFile answers the same question `Read` and `Grep` do, so in the
    visible surface it competes with them on every file question and wins
    sometimes when a range would have done. Deferred, it costs one search, and
    `Read` names it in the truncation header at the moment it helps.
    AnalyzeCode is dearer still: an unscoped repository pass, so naming the
    question first is the point.
    """
    tools, _, _ = seed_default_tools()
    by_name = {tool_name(tool): tool for tool in tools}

    assert by_name["AnalyzeFile"].defer_loading is True
    assert by_name["AnalyzeCode"].defer_loading is True
    # Still seeded: deferred is one search away, absent is nowhere.
    assert "AnalyzeFile" in by_name and "AnalyzeCode" in by_name


def test_lsp_reads_are_seeded_visible_and_rename_is_not(monkeypatch):
    """Navigation replaces a Grep-plus-Read chain; rename rewrites the tree.

    The visible set is pinned by name: the deferral list fails open, so a
    renamed or added LSP tool must fail this test rather than ship visible.
    """
    monkeypatch.setattr(
        "zrb.llm.capabilities.lsp.configs.detect_available_lsp_servers",
        lambda: {"python": "pylsp"},
    )
    tools, _, _ = seed_default_tools()
    by_name = {tool_name(tool): tool for tool in tools}

    visible = {
        name
        for name, tool in by_name.items()
        if name.startswith("Lsp") and getattr(tool, "defer_loading", False) is False
    }
    assert visible == {
        "LspFindDefinition",
        "LspFindReferences",
        "LspGetDiagnostics",
        "LspGetDocumentSymbols",
        "LspGetHoverInfo",
        "LspListServers",
    }
    assert by_name["LspRenameSymbol"].defer_loading is True
    assert by_name["LspGetWorkspaceSymbols"].defer_loading is True


def _as_list(built):
    """A factory may answer with one tool or a list of them."""
    return built if isinstance(built, list) else [built]


def _count_toolsets(toolset_factories) -> int:
    """How many toolsets the seed's per-run factories build.

    Every factory is asked, not one by index: what the test pins is that no
    built-in factory starts a server, however the list grows.
    """
    return sum(len(factory(None) or []) for factory in toolset_factories)
