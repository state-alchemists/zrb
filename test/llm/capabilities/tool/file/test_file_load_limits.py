"""Write and Edit load a file whole, so they refuse one that is too big or not a file.

(`check_loadable_file` in `zrb/llm/capabilities/tool/file/observation.py`.)
"""

import asyncio
import os
from unittest.mock import AsyncMock, patch

import pytest

from zrb.llm.capabilities.tool.file import observation, replace_in_file, write_file
from zrb.llm.capabilities.tool.file.observation import clear_observed


@pytest.fixture(autouse=True)
def _isolated_state(monkeypatch):
    clear_observed()
    monkeypatch.setattr(observation, "MAX_TEXT_FILE_BYTES", 64)
    with patch(
        "zrb.llm.capabilities.tool.file.post_write_check.lsp_manager.get_diagnostics",
        new=AsyncMock(return_value={"found": False, "diagnostics": []}),
    ):
        yield
    clear_observed()


def test_edit_refuses_a_file_over_the_limit_and_leaves_it(tmp_path):
    target = tmp_path / "big.txt"
    target.write_text("a" * 100, encoding="utf-8")

    result = asyncio.run(replace_in_file(str(target), "a", "b"))

    assert result.startswith("Error:") and "too large" in result
    assert target.read_text(encoding="utf-8") == "a" * 100


def test_edit_still_edits_a_file_within_the_limit(tmp_path):
    target = tmp_path / "ok.txt"
    target.write_text("aaa", encoding="utf-8")

    result = asyncio.run(replace_in_file(str(target), "aaa", "bbb"))

    assert "Successfully updated" in result
    assert target.read_text(encoding="utf-8") == "bbb"


@pytest.mark.parametrize("mode", ["w", "a"])
def test_write_refuses_to_load_a_file_over_the_limit(tmp_path, mode):
    target = tmp_path / "big.txt"
    target.write_text("a" * 100, encoding="utf-8")

    result = asyncio.run(write_file(str(target), "new", mode=mode))

    assert result.startswith("Error:") and "too large" in result
    assert target.read_text(encoding="utf-8") == "a" * 100


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_write_and_edit_refuse_a_pipe_instead_of_blocking_on_it(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)

    edit = asyncio.run(replace_in_file(str(fifo), "a", "b"))
    write = asyncio.run(write_file(str(fifo), "x", mode="a"))

    assert "not a regular file" in edit
    assert "not a regular file" in write
