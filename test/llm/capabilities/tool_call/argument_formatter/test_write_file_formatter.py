"""Tests for write_file_formatter.py."""

import json
import os
import tempfile
from unittest.mock import patch

import pytest
from pydantic_ai.messages import ToolCallPart


class MockUI:
    """Mock UI for testing."""

    display = input = tools = property(lambda self: self)

    def __init__(self):
        self.outputs = []

    def append_to_output(self, text, end=""):
        self.outputs.append(text)


def _call(args, tool_name="Write") -> ToolCallPart:
    """The real ToolCallPart the formatter is handed in production."""
    return ToolCallPart(tool_name=tool_name, args=args)


class TestWriteFileFormatter:
    """Test write_file_formatter function."""

    @pytest.mark.asyncio
    async def test_non_write_tool_returns_none(self):
        """Test that non-Write tools return None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            write_file_formatter,
        )

        ui = MockUI()
        call = _call({"path": "/tmp/test"}, tool_name="Read")

        result = await write_file_formatter(ui, call, "")
        assert result is None

    @pytest.mark.asyncio
    async def test_missing_path_returns_none(self):
        """Test that missing path returns None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            write_file_formatter,
        )

        ui = MockUI()
        call = _call({"content": "test content"})

        result = await write_file_formatter(ui, call, "")
        assert result is None

    @pytest.mark.asyncio
    async def test_missing_content_returns_none(self):
        """Test that missing content returns None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            write_file_formatter,
        )

        ui = MockUI()
        call = _call({"path": "/tmp/test.txt"})

        result = await write_file_formatter(ui, call, "")
        assert result is None

    @pytest.mark.asyncio
    async def test_successful_new_file(self, tmp_path):
        """Test formatting for a new file."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            write_file_formatter,
        )

        ui = MockUI()
        call = _call(
            {
                "path": str(tmp_path / "newfile.txt"),
                "content": "Hello World",
            }
        )

        with patch(
            "zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter.format_diff"
        ) as mock_diff:
            mock_diff.return_value = "created diff"

            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
            ) as mock_render:
                mock_render.return_value = "rendered"

                result = await write_file_formatter(ui, call, "")

                assert result is not None
                assert "newfile.txt" in result or "File:" in result

    @pytest.mark.asyncio
    async def test_successful_existing_file(self):
        """Test formatting for overwriting an existing file."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            write_file_formatter,
        )

        ui = MockUI()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("old content")
            temp_path = f.name

        try:
            call = _call(
                {
                    "path": temp_path,
                    "content": "new content",
                }
            )

            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter.format_diff"
            ) as mock_diff:
                mock_diff.return_value = "diff content"

                with patch(
                    "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
                ) as mock_render:
                    mock_render.return_value = "rendered diff"

                    result = await write_file_formatter(ui, call, "")

                    assert result is not None
        finally:
            os.unlink(temp_path)

    @pytest.mark.asyncio
    async def test_append_mode(self):
        """Test formatting with append mode."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            write_file_formatter,
        )

        ui = MockUI()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("existing")
            temp_path = f.name

        try:
            call = _call(
                {
                    "path": temp_path,
                    "content": " appended",
                    "mode": "a",
                }
            )

            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter.format_diff"
            ) as mock_diff:
                mock_diff.return_value = "append diff"

                with patch(
                    "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
                ) as mock_render:
                    mock_render.return_value = "rendered"

                    result = await write_file_formatter(ui, call, "")
                    assert result is not None
        finally:
            os.unlink(temp_path)

    @pytest.mark.asyncio
    async def test_args_as_string(self, tmp_path):
        """Test handling args as JSON string."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            write_file_formatter,
        )

        ui = MockUI()
        args_str = json.dumps({"path": str(tmp_path / "test.txt"), "content": "test"})
        call = _call(args_str)

        with patch(
            "zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter.format_diff"
        ) as mock_diff:
            mock_diff.return_value = "diff"

            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
            ) as mock_render:
                mock_render.return_value = "rendered"

                result = await write_file_formatter(ui, call, "")
                assert result is not None


class TestFormatSingleWrite:
    """Test format_single_write helper function."""

    def test_new_file_format(self, tmp_path):
        """Test formatting for new file."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            format_single_write,
        )

        ui = MockUI()

        with patch(
            "zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter.format_diff"
        ) as mock_diff:
            mock_diff.return_value = "new file diff"

            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
            ) as mock_render:
                mock_render.return_value = "rendered"

                result = format_single_write(
                    str(tmp_path / "file.txt"), "content", "w", ui
                )
                assert result is not None
                assert "New File" in result or "new" in result.lower()

    def test_overwrite_format(self):
        """Test formatting for overwrite."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            format_single_write,
        )

        ui = MockUI()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("old")
            temp_path = f.name

        try:
            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter.format_diff"
            ) as mock_diff:
                mock_diff.return_value = "overwrite diff"

                with patch(
                    "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
                ) as mock_render:
                    mock_render.return_value = "rendered"

                    result = format_single_write(temp_path, "new content", "w", ui)
                    assert result is not None
        finally:
            os.unlink(temp_path)

    def test_append_format(self):
        """Test formatting for append."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            format_single_write,
        )

        ui = MockUI()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("existing")
            temp_path = f.name

        try:
            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter.format_diff"
            ) as mock_diff:
                mock_diff.return_value = "append diff"

                with patch(
                    "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
                ) as mock_render:
                    mock_render.return_value = "rendered"

                    result = format_single_write(temp_path, " appended", "a", ui)
                    assert result is not None
                    assert "Append" in result
        finally:
            os.unlink(temp_path)

    def test_no_changes_format(self):
        """Test formatting when no changes."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            format_single_write,
        )

        ui = MockUI()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("same content")
            temp_path = f.name

        try:
            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter.format_diff"
            ) as mock_diff:
                mock_diff.return_value = None  # No changes

                result = format_single_write(temp_path, "same content", "w", ui)
                assert "No changes" in result
        finally:
            os.unlink(temp_path)

    def test_expand_home_path(self):
        """Test that ~ is expanded in path."""
        from zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter import (
            format_single_write,
        )

        ui = MockUI()

        with patch(
            "zrb.llm.capabilities.tool_call.argument_formatter.write_file_formatter.format_diff"
        ) as mock_diff:
            mock_diff.return_value = "diff"

            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
            ) as mock_render:
                mock_render.return_value = "rendered"

                # Path with ~ will be expanded
                result = format_single_write("~/some_file.txt", "content", "w", ui)
                # Should work (file won't exist)
                assert result is not None
