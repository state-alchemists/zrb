"""The memory package re-exports the three tools under the names a model sees."""

from zrb.llm.capabilities.permission import Capability, tool_capability
from zrb.llm.capabilities.tool.memory import forget, remember, search_memory


def test_the_package_exports_the_three_public_tools():
    names = {tool.__name__ for tool in (search_memory, remember, forget)}
    assert names == {"SearchMemory", "Remember", "Forget"}


def test_the_tools_keep_the_capability_they_are_tagged_with():
    assert tool_capability(search_memory) is Capability.READ
    assert tool_capability(remember) is Capability.EDIT
    assert tool_capability(forget) is Capability.EDIT
