import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.capabilities.tool.code import analyze_code


@pytest.fixture(autouse=True)
def _stub_agent_builder():
    """analyze_code builds an agent; the tests only care about run_agent."""
    with patch(
        "zrb.llm.capabilities.tool.code.analysis.create_agent", return_value=MagicMock()
    ):
        yield


@pytest.fixture
def temp_code_dir(tmp_path):
    d = tmp_path / "test_code_tool"
    d.mkdir()
    (d / "main.py").write_text("def main(): print('hello')")
    (d / "util.py").write_text("def helper(): return 42")
    return str(d)


@pytest.fixture
def lsp_env():
    """Patch LSP manager + run_agent so analyze_code takes the LSP code path.

    Tests configure the yielded mocks (symbols/diagnostics/servers/run) to steer
    which branch of `_get_file_metadatas_with_lsp` executes.
    """
    with (
        patch(
            "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
        ) as run,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.list_available_servers",
            return_value={"python": "pylsp"},
        ) as servers,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.get_document_symbols",
            new_callable=AsyncMock,
        ) as sym,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.get_diagnostics",
            new_callable=AsyncMock,
        ) as diag,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.shutdown_all",
            new_callable=AsyncMock,
        ),
    ):
        run.return_value = ("result", [])
        sym.return_value = {"found": False}
        diag.return_value = {"found": False}
        yield {"run": run, "servers": servers, "sym": sym, "diag": diag}


@pytest.mark.asyncio
async def test_analyze_code_basic(temp_code_dir):
    from unittest.mock import AsyncMock, patch

    with patch(
        "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
    ) as mock_run:
        mock_run.return_value = ("Analysis result", [])

        res = await analyze_code(temp_code_dir, "What does main() do?", use_lsp=False)

        assert "Analysis result" in res
        mock_run.assert_called()


@pytest.mark.asyncio
async def test_extractor_payload_carries_line_numbers(temp_code_dir):
    """The extractor can only cite `path:line` if it is handed numbers."""
    with patch(
        "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
    ) as run:
        run.return_value = ("analysis", [])
        await analyze_code(temp_code_dir, "query", use_lsp=False)

    payload = json.loads(run.call_args_list[0].kwargs["message"])
    contents = {
        json.loads(entry)["path"]: json.loads(entry)["content"]
        for entry in payload["files"]
    }
    assert contents["main.py"] == "     1\tdef main(): print('hello')"


def test_a_truncated_payload_ends_on_a_line_boundary():
    """A numbered line cut in half is a citation the reader cannot reproduce."""
    from zrb.llm.capabilities.tool.code.analysis import _fit_file_payload

    content = "".join(
        f"{number:>6}\tline number {number}\n" for number in range(1, 500)
    )
    json_text, _ = _fit_file_payload({"path": "big.py", "content": content}, 200)

    fitted = json.loads(json_text)["content"]
    marker = "\n...[TRUNCATED]"
    assert fitted.endswith(marker)
    body = fitted[: -len(marker)]
    assert body.endswith("\n")
    assert all(
        line.split("\t")[1].startswith("line number ") for line in body.splitlines()
    )


@pytest.mark.asyncio
async def test_analyze_code_with_lsp(temp_code_dir):
    with (
        patch(
            "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
        ) as mock_run,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.list_available_servers",
            return_value={"python": "pylsp"},
        ),
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.get_document_symbols",
            new_callable=AsyncMock,
        ) as mock_sym,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.get_diagnostics",
            new_callable=AsyncMock,
        ) as mock_diag,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.shutdown_all",
            new_callable=AsyncMock,
        ),
    ):

        mock_run.return_value = ("LSP Analysis result", [])
        mock_sym.return_value = {
            "found": True,
            "symbols": [{"name": "main", "kind": 12, "line": 1}],
        }
        mock_diag.return_value = {"found": True, "count": 0, "diagnostics": []}

        res = await analyze_code(temp_code_dir, "What symbols are there?", use_lsp=True)

        assert "LSP Analysis result" in res
        mock_run.assert_called()
        mock_sym.assert_called()


@pytest.mark.asyncio
async def test_analyze_code_does_not_shutdown_global_lsp_manager(temp_code_dir):
    """analyze_code must not shut down the global lsp_manager, which
    post_write_check.py shares."""
    with (
        patch(
            "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
        ) as mock_run,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.list_available_servers",
            return_value={"python": "pylsp"},
        ),
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.get_document_symbols",
            new_callable=AsyncMock,
        ) as mock_sym,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.get_diagnostics",
            new_callable=AsyncMock,
        ) as mock_diag,
        patch(
            "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.shutdown_all",
            new_callable=AsyncMock,
        ) as mock_shutdown_all,
    ):
        mock_run.return_value = ("LSP Analysis result", [])
        mock_sym.return_value = {"found": False}
        mock_diag.return_value = {"found": False}

        await analyze_code(temp_code_dir, "What symbols are there?", use_lsp=True)

        mock_shutdown_all.assert_not_called()


@pytest.mark.asyncio
async def test_analyze_code_multi_chunk(temp_code_dir):
    from unittest.mock import AsyncMock, patch

    # Force multi-chunk by mocking CFG in the module
    with (
        patch(
            "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
        ) as mock_run,
        patch("zrb.llm.capabilities.tool.code.analysis.CFG") as mock_cfg,
    ):

        mock_cfg.LLM_REPO_ANALYSIS_EXTRACTION_TOKEN_THRESHOLD = 10
        mock_cfg.LLM_REPO_ANALYSIS_SUMMARIZATION_TOKEN_THRESHOLD = 1000
        mock_run.return_value = ("Chunk result", [])

        res = await analyze_code(temp_code_dir, "query", use_lsp=False)

        assert "Chunk result" in res
        # Should be called at least twice
        assert mock_run.call_count >= 2


@pytest.mark.asyncio
async def test_analyze_code_summarization_loop(temp_code_dir):
    from unittest.mock import AsyncMock, patch

    # Mock extract_info to return multiple results, forcing summarization
    with (
        patch(
            "zrb.llm.capabilities.tool.code.analysis.extract_info",
            new_callable=AsyncMock,
        ) as mock_extract,
        patch(
            "zrb.llm.capabilities.tool.code.analysis.run_repo_agent",
            new_callable=AsyncMock,
        ) as mock_run_agent,
    ):

        mock_extract.return_value = ["info1", "info2"]
        mock_run_agent.side_effect = lambda agent, q, content, key, out: out.append(
            "summarized"
        )

        res = await analyze_code(temp_code_dir, "query", use_lsp=False)

        assert res == "summarized"
        mock_run_agent.assert_called()


@pytest.mark.asyncio
async def test_get_lsp_context_error(temp_code_dir):

    from zrb.llm.capabilities.tool.code import get_lsp_context

    with patch(
        "zrb.llm.capabilities.lsp.manager.manager.lsp_manager.get_document_symbols",
        side_effect=Exception("LSP error"),
    ):
        res = await get_lsp_context("main.py", temp_code_dir)
        assert res is None


@pytest.mark.asyncio
async def test_analyze_code_path_not_found():
    res = await analyze_code("/non/existent/path", "query")
    assert "Error" in res
    assert "not found" in res
    assert "[SYSTEM SUGGESTION]" in res


def test_get_file_metadatas_patterns(temp_code_dir):
    from zrb.llm.capabilities.tool.code import get_file_metadatas

    # Test exclude pattern - use wildcard to match main.py
    metadatas = get_file_metadatas(temp_code_dir, ["py"], None, ["main*"])
    assert len(metadatas) == 1
    assert metadatas[0]["path"] == "util.py"

    # Test include pattern
    metadatas = get_file_metadatas(temp_code_dir, ["py"], ["main*"], [])
    assert len(metadatas) == 1
    assert metadatas[0]["path"] == "main.py"


@pytest.mark.asyncio
async def test_file_pattern_known_extension(temp_code_dir):
    # "*.py" -> py is a known extension, extensions narrows to ["py"] (106-109)
    with patch(
        "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
    ) as run:
        run.return_value = ("ext result", [])
        res = await analyze_code(
            temp_code_dir, "query", file_pattern="*.py", use_lsp=False
        )
    assert "ext result" in res


@pytest.mark.asyncio
async def test_file_pattern_unknown_extension_uses_include(temp_code_dir):
    # "*.xyz" -> xyz not a known ext, becomes an include glob (110-111);
    # nothing matches -> "No files found" (142).
    with patch(
        "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
    ):
        res = await analyze_code(
            temp_code_dir, "query", file_pattern="*.xyz", use_lsp=False
        )
    assert "No files found" in res


@pytest.mark.asyncio
async def test_file_pattern_literal_name(temp_code_dir):
    # "main.py" (no "*.") -> literal include pattern (112-113)
    with patch(
        "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
    ) as run:
        run.return_value = ("literal result", [])
        res = await analyze_code(
            temp_code_dir, "query", file_pattern="main.py", use_lsp=False
        )
    assert "literal result" in res


@pytest.mark.asyncio
async def test_lsp_requested_but_no_servers(temp_code_dir, lsp_env):
    # use_lsp=True but no servers -> falls back to plain file reading (128-129)
    lsp_env["servers"].return_value = {}
    res = await analyze_code(temp_code_dir, "query", use_lsp=True)
    assert "result" in res


@pytest.mark.asyncio
async def test_no_matching_files(tmp_path):
    # Directory with only a non-code file -> extension check skips it (192),
    # then "No files found" (142).
    d = tmp_path / "empty_code"
    d.mkdir()
    (d / "notes.xyz").write_text("not code")
    with patch(
        "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
    ):
        res = await analyze_code(str(d), "query", use_lsp=False)
    assert "No files found" in res


@pytest.mark.asyncio
async def test_no_extracted_info(temp_code_dir):
    # extract_info yields nothing -> "No information could be extracted" (154)
    with patch(
        "zrb.llm.capabilities.tool.code.analysis.extract_info", new_callable=AsyncMock
    ) as extract:
        extract.return_value = []
        res = await analyze_code(temp_code_dir, "query", use_lsp=False)
    assert "No information could be extracted" in res


@pytest.mark.asyncio
async def test_read_error_skips_file(tmp_path):
    d = tmp_path / "read_err"
    d.mkdir()
    (d / "main.py").write_text("def main(): pass")
    (d / "trap.py").write_text("def trap(): pass")

    real_open = open

    def fake_open(path, *args, **kwargs):
        if str(path).endswith("trap.py"):
            raise OSError("boom")
        return real_open(path, *args, **kwargs)

    with (
        patch(
            "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
        ) as run,
        patch("builtins.open", side_effect=fake_open),
    ):
        run.return_value = ("partial result", [])
        res = await analyze_code(str(d), "query", use_lsp=False)
    # main.py still analyzed; trap.py silently skipped (204-205)
    assert "partial result" in res


# --- sandbox: files the analyzer would read are judged one by one -----------


def _code_sandbox(project, deny_dir):
    from zrb.llm.capabilities.sandbox import SandboxPolicy

    return SandboxPolicy(
        enabled=True,
        writable_paths=(str(project),),
        deny_read_paths=(str(deny_dir),),
    )


@pytest.mark.asyncio
async def test_analyze_code_skips_a_deny_root_under_the_directory(tmp_path):
    """The gate judges `path=tmp_path`, which is not itself denied.

    AnalyzeCode then reads every file beneath it with a sub-agent, so a
    deny-read root under the passed parent — and a workspace symlink into one —
    must not reach that sub-agent. Checking only the argument is not enough.
    """
    from zrb.llm.capabilities.sandbox import sandbox_policy

    project = tmp_path / "proj"
    project.mkdir()
    (project / "main.py").write_text("def visible(): return 1\n")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "settings.py").write_text("TOP_SECRET_KEY = 'x'\n")
    (project / "innocent.py").symlink_to(secrets / "settings.py")

    with (
        sandbox_policy(_code_sandbox(project, secrets)),
        patch(
            "zrb.llm.capabilities.tool.code.analysis.run_agent", new_callable=AsyncMock
        ) as run,
    ):
        run.return_value = ("analysis", [])
        res = await analyze_code(str(tmp_path), "query", use_lsp=False, gitignore=False)

    assert res == "analysis"
    sent = repr(run.call_args_list)
    assert "TOP_SECRET_KEY" not in sent
    assert "main.py" in sent


@pytest.mark.asyncio
async def test_analyze_code_skips_a_denied_file_on_the_lsp_fallback(tmp_path, lsp_env):
    """The LSP path reads the same collected files, so its fallback must not
    read a denied one either."""
    from zrb.llm.capabilities.sandbox import sandbox_policy

    project = tmp_path / "proj"
    project.mkdir()
    (project / "main.py").write_text("def visible(): return 1\n")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "settings.py").write_text("TOP_SECRET_KEY = 'x'\n")

    with sandbox_policy(_code_sandbox(project, secrets)):
        await analyze_code(str(tmp_path), "query", use_lsp=True, gitignore=False)

    asked_paths = [call.args[0] for call in lsp_env["sym"].call_args_list]
    assert asked_paths  # main.py is still analyzed
    assert not any("secrets" in path for path in asked_paths)
    assert "TOP_SECRET_KEY" not in repr(lsp_env["run"].call_args_list)


@pytest.mark.asyncio
async def test_analyze_code_skips_oversized_and_non_regular_files(tmp_path):
    from zrb.llm.capabilities.tool.code import source_files

    d = tmp_path / "repo"
    d.mkdir()
    (d / "small.py").write_text("x = 1")
    (d / "huge.py").write_text("y = 2")
    (d / "link_dir.py").mkdir()

    real_getsize = source_files.os.path.getsize
    with patch.object(
        source_files.os.path,
        "getsize",
        side_effect=lambda p: (
            source_files.MAX_TEXT_FILE_BYTES + 1
            if p.endswith("huge.py")
            else real_getsize(p)
        ),
    ):
        metadatas = source_files.get_file_metadatas(str(d), ["py"], None, [])

    assert [m["path"] for m in metadatas] == ["small.py"]


@pytest.mark.asyncio
async def test_analyze_code_resolves_a_relative_path_inside_the_active_worktree(
    tmp_path,
):
    from zrb.llm.contracts.shared.ambient_state import active_worktree

    wt = tmp_path / "wt"
    (wt / "pkg").mkdir(parents=True)
    (wt / "pkg" / "mod.py").write_text("def f(): pass")

    token = active_worktree.set(str(wt))
    try:
        with (
            patch(
                "zrb.llm.capabilities.tool.code.analysis.extract_info",
                new_callable=AsyncMock,
                return_value=["only"],
            ) as extract,
        ):
            res = await analyze_code("pkg", "query", use_lsp=False)
    finally:
        active_worktree.reset(token)

    assert res == "only"
    paths = [m["path"] for m in extract.call_args.kwargs["file_metadatas"]]
    assert paths == ["mod.py"]
