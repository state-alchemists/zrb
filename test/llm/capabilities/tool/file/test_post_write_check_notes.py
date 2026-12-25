"""Tests for what the post-write check calls a failure and what it only notes.

A failure is what the write broke: a syntax error, an undefined name the file
did not already have, an error nothing here recognises. A language server's
import-resolution and type-checker findings are a non-failing ``[NOTE]`` on the
lines the write added, so a server that resolves ``zrb`` to another checkout (a
git worktree) cannot make a correct edit read as a failed one.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from zrb.llm.capabilities.tool.file.post_write_check import (
    format_post_write_diagnostics,
)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def project_dir(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    return tmp_path


def _lsp_reports(*diagnostics):
    return AsyncMock(return_value={"found": True, "diagnostics": list(diagnostics)})


def _format(path, lsp, previous=None):
    with patch(
        "zrb.llm.capabilities.tool.file.post_write_check.lsp_manager.get_diagnostics",
        new=lsp,
    ):
        return _run(format_post_write_diagnostics(str(path), previous))


def test_an_unknown_import_symbol_is_a_note_not_a_failure(project_dir):
    """The worktree false alarm: the server resolves `zrb` to another checkout,
    so a symbol the write added there reads as unknown."""
    path = project_dir / "mod.py"
    path.write_text("from zrb.util import brand_new\n\nbrand_new()\n")
    result = _format(
        path,
        _lsp_reports(
            {
                "line": 1,
                "message": '"brand_new" is unknown import symbol',
                "code": "reportAttributeAccessIssue",
            }
        ),
    )
    assert not result.startswith("FAILED:")
    assert "treat this as a failed edit" not in result
    assert result.startswith("[NOTE]")
    assert "brand_new" in result


def test_a_type_checker_complaint_on_a_written_line_is_a_note(project_dir):
    path = project_dir / "mod.py"
    path.write_text("def f(a, b):\n    return a\n\nf(1)\n")
    result = _format(
        path,
        _lsp_reports(
            {
                "line": 4,
                "message": 'Argument missing for parameter "b"',
                "code": "reportCallIssue",
            }
        ),
        previous="def f(a, b):\n    return a\n",
    )
    assert result.startswith("[NOTE]")
    assert 'Argument missing for parameter "b"' in result
    assert "FAILED" not in result


def test_a_type_checker_complaint_the_write_left_alone_is_silent(project_dir):
    previous = "x: int = 'a'\n\ny = 1\n"
    path = project_dir / "mod.py"
    path.write_text("x: int = 'a'\n\ny = 2\n")
    result = _format(
        path,
        _lsp_reports(
            {
                "line": 1,
                "message": 'Type "str" is not assignable to declared type "int"',
                "code": "reportAssignmentType",
            }
        ),
        previous=previous,
    )
    assert result == ""


def test_a_pyright_undefined_variable_is_left_to_pyflakes(project_dir):
    """pyright and pyflakes name the same undefined variable; one FAILED, no
    duplicate note."""
    path = project_dir / "typo.py"
    path.write_text("def main():\n    prnit('hi')\n")
    result = _format(
        path,
        _lsp_reports(
            {
                "line": 2,
                "message": '"prnit" is not defined',
                "code": "reportUndefinedVariable",
            }
        ),
    )
    assert result.startswith("FAILED:")
    assert "1 error(s)" in result
    assert "[NOTE]" not in result


def test_a_failure_carries_the_notes_after_it(project_dir):
    path = project_dir / "mod.py"
    path.write_text("def main():\n    prnit('hi')\n")
    result = _format(
        path,
        _lsp_reports(
            {
                "line": 1,
                "message": 'Import "x" could not be resolved',
                "code": "reportMissingImports",
            }
        ),
    )
    assert result.startswith("FAILED:")
    assert result.index("[SYSTEM SUGGESTION]") < result.index("[NOTE]")


def test_an_undefined_name_the_file_already_had_is_not_the_writes_doing(project_dir):
    previous = "def main():\n    prnit('hi')\n"
    path = project_dir / "typo.py"
    path.write_text("# header\n" + previous + "\nx = 1\n")
    result = _format(path, _lsp_reports(), previous=previous)
    assert result == ""


def test_a_second_use_of_an_undefined_name_is_one_the_write_added(project_dir):
    previous = "def main():\n    prnit('hi')\n"
    path = project_dir / "typo.py"
    path.write_text(previous + "    prnit('again')\n")
    result = _format(path, _lsp_reports(), previous=previous)
    assert result.startswith("FAILED:")
    assert "1 error(s)" in result


def test_a_syntax_error_fails_even_when_the_file_was_broken_before(project_dir):
    previous = "def f(:\n    pass\n"
    path = project_dir / "broken.py"
    path.write_text("def f(:\n    pass\n\nx = 1\n")
    result = _format(path, _lsp_reports(), previous=previous)
    assert result.startswith("FAILED:")
    assert "SyntaxError" in result
