"""Tests for replace_in_file_formatter.py."""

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


def _call(args, tool_name="Edit") -> ToolCallPart:
    """The real ToolCallPart the formatter is handed in production."""
    return ToolCallPart(tool_name=tool_name, args=args)


class TestReplaceInFileFormatter:
    """Test replace_in_file_formatter function."""

    @pytest.mark.asyncio
    async def test_non_edit_tool_returns_none(self):
        """Test that non-Edit tools return None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()
        call = _call({"path": "/tmp/test"}, tool_name="Write")

        result = await replace_in_file_formatter(ui, call, "")
        assert result is None

    @pytest.mark.asyncio
    async def test_missing_path_returns_none(self):
        """Test that missing path returns None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()
        call = _call({"old_text": "a", "new_text": "b"})

        result = await replace_in_file_formatter(ui, call, "")
        assert result is None

    @pytest.mark.asyncio
    async def test_missing_old_text_returns_none(self):
        """Test that missing old_text returns None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()
        call = _call({"path": "/tmp/test", "new_text": "b"})

        result = await replace_in_file_formatter(ui, call, "")
        assert result is None

    @pytest.mark.asyncio
    async def test_missing_new_text_returns_none(self):
        """Test that missing new_text returns None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()
        call = _call({"path": "/tmp/test", "old_text": "a"})

        result = await replace_in_file_formatter(ui, call, "")
        assert result is None

    @pytest.mark.asyncio
    async def test_nonexistent_file_returns_none(self):
        """Test that nonexistent file returns None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()
        call = _call(
            {
                "path": "/nonexistent/path/to/file.txt",
                "old_text": "a",
                "new_text": "b",
            }
        )

        result = await replace_in_file_formatter(ui, call, "")
        assert result is None

    @pytest.mark.asyncio
    async def test_old_text_not_in_file_returns_none(self):
        """Test that old_text not in file content returns None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("This is some content")
            temp_path = f.name

        try:
            call = _call(
                {
                    "path": temp_path,
                    "old_text": "nonexistent text",
                    "new_text": "replacement",
                }
            )

            result = await replace_in_file_formatter(ui, call, "")
            assert result is None
        finally:
            os.unlink(temp_path)

    @pytest.mark.asyncio
    async def test_successful_format(self):
        """Test successful formatting of replace_in_file."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("Hello World")
            temp_path = f.name

        try:
            call = _call(
                {
                    "path": temp_path,
                    "old_text": "World",
                    "new_text": "Universe",
                }
            )

            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter.format_diff"
            ) as mock_diff:
                mock_diff.return_value = "diff content"

                with patch(
                    "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
                ) as mock_render:
                    mock_render.return_value = "rendered diff"

                    result = await replace_in_file_formatter(ui, call, "")

                    assert result is not None
                    assert temp_path in result or "File:" in result
        finally:
            os.unlink(temp_path)

    @pytest.mark.asyncio
    async def test_args_as_string(self):
        """Test handling args as JSON string."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("Test content")
            temp_path = f.name

        try:
            args_str = json.dumps(
                {"path": temp_path, "old_text": "Test", "new_text": "New"}
            )
            call = _call(args_str)

            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter.format_diff"
            ) as mock_diff:
                mock_diff.return_value = "diff"

                with patch(
                    "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown"
                ) as mock_render:
                    mock_render.return_value = "rendered"

                    result = await replace_in_file_formatter(ui, call, "")
                    assert result is not None
        finally:
            os.unlink(temp_path)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("count", [1, 2])
    async def test_a_count_below_the_matches_shows_no_diff(self, count):
        """`Edit` refuses this call, so no diff previews a change it never makes."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("test test test")
            temp_path = f.name

        try:
            call = _call(
                {
                    "path": temp_path,
                    "old_text": "test",
                    "new_text": "demo",
                    "count": count,
                }
            )
            with patch(
                "zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter.format_diff"
            ) as mock_diff:
                result = await replace_in_file_formatter(MockUI(), call, "")
            assert result is None
            mock_diff.assert_not_called()
        finally:
            os.unlink(temp_path)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("count", [-1, 3])
    async def test_a_count_covering_every_match_diffs_them_all(self, count):
        """Every match changes, and the diff is taken against that result."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("test test test")
            temp_path = f.name

        try:
            call = _call(
                {
                    "path": temp_path,
                    "old_text": "test",
                    "new_text": "demo",
                    "count": count,
                }
            )
            with (
                patch(
                    "zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter.format_diff",
                    return_value="diff",
                ) as mock_diff,
                patch(
                    "zrb.llm.capabilities.tool_call.argument_formatter.util.render_markdown",
                    return_value="rendered",
                ),
            ):
                await replace_in_file_formatter(MockUI(), call, "")
            mock_diff.assert_called_once_with(
                "test test test", "demo demo demo", temp_path
            )
        finally:
            os.unlink(temp_path)

    @pytest.mark.asyncio
    async def test_no_change_returns_none(self):
        """Test that no change in content returns None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("same content")
            temp_path = f.name

        try:
            call = _call(
                {
                    "path": temp_path,
                    "old_text": "same",
                    "new_text": "same",  # Same as old
                }
            )

            result = await replace_in_file_formatter(ui, call, "")
            assert result is None
        finally:
            os.unlink(temp_path)

    @pytest.mark.asyncio
    async def test_exception_returns_none(self):
        """Test that exceptions return None."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()
        call = _call(
            {
                "path": "/some/path",
                "old_text": "a",
                "new_text": "b",
            }
        )

        # Force an exception by having invalid JSON
        call.args = "{invalid json"

        result = await replace_in_file_formatter(ui, call, "")
        assert result is None


class TestReplaceInFileFormatterEdgeCases:
    """Test edge cases in replace_in_file_formatter."""

    @pytest.mark.asyncio
    async def test_expanded_home_path(self):
        """Test that ~ is expanded in path."""
        from zrb.llm.capabilities.tool_call.argument_formatter.replace_in_file_formatter import (
            replace_in_file_formatter,
        )

        ui = MockUI()
        # This tests path expansion; the file does not exist.
        call = _call(
            {
                "path": "~/nonexistent_file.txt",
                "old_text": "a",
                "new_text": "b",
            }
        )

        result = await replace_in_file_formatter(ui, call, "")
        assert result is None
