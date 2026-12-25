"""`zrb.llm.contracts.types`: eager re-exports, and the one name that is not."""

import pytest

from zrb.llm.contracts import types


def test_mcp_toolset_resolves_to_the_pydantic_ai_class_on_first_access():
    from pydantic_ai.mcp import MCPToolset

    assert types.MCPToolset is MCPToolset


def test_an_unknown_name_is_an_attribute_error():
    with pytest.raises(AttributeError, match="no attribute 'NoSuchName'"):
        types.NoSuchName  # noqa: B018
