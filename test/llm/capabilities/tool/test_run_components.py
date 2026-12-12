"""A tool that runs a model of its own files that run under its own name.

The line a run writes carries the ambient component, so what these cases pin is
the tag at each call site: without it the run is recorded and reads as one of
the conversation's own rounds, which is the gap the debt register in
`test/architecture/test_every_model_run_is_attributed.py` used to hold.
"""

from unittest.mock import patch

import pytest

from zrb.llm.capabilities.tool.code.analysis import run_repo_agent
from zrb.llm.capabilities.tool.file.analyze import analyze_file
from zrb.llm.capabilities.tool.multimodal_describe import describe_binary_attachment
from zrb.llm.capabilities.tool.web.open_page import _summarize_web_content
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_ANALYZE_CODE,
    COMPONENT_ANALYZE_FILE,
    COMPONENT_ATTACHMENT,
    COMPONENT_MAIN,
    COMPONENT_WEB_FETCH,
    current_component,
)
from zrb.llm.engine.agent.types import BinaryContent

ANALYZE_FILE = "zrb.llm.capabilities.tool.file.analyze"
ANALYZE_CODE = "zrb.llm.capabilities.tool.code.analysis"
WEB_OPEN_PAGE = "zrb.llm.capabilities.tool.web.open_page"
DESCRIBE = "zrb.llm.capabilities.tool.multimodal_describe"


def _spy(seen: list[str]):
    """A `run_agent` that records the component the run would be filed under."""

    async def fake_run_agent(**kwargs):
        seen.append(current_component())
        return ("answer", [])

    return fake_run_agent


@pytest.mark.asyncio
async def test_analyze_file_files_its_run_under_itself(tmp_path):
    target = tmp_path / "note.txt"
    target.write_text("line one\n", encoding="utf-8")
    seen: list[str] = []
    with (
        patch(f"{ANALYZE_FILE}.create_agent"),
        patch(f"{ANALYZE_FILE}.run_agent", new=_spy(seen)),
    ):
        assert await analyze_file(str(target), "what does it say?") == "answer"

    assert seen == [COMPONENT_ANALYZE_FILE]
    assert current_component() == COMPONENT_MAIN


@pytest.mark.asyncio
async def test_analyze_code_files_each_pass_under_itself():
    """One repository pass is a batch per extractor call and a buffer per
    summarizer call; both reach the model through this one function."""
    seen: list[str] = []
    with patch(f"{ANALYZE_CODE}.run_agent", new=_spy(seen)):
        await run_repo_agent("agent", "q", "content", "files", [])

    assert seen == [COMPONENT_ANALYZE_CODE]
    assert current_component() == COMPONENT_MAIN


@pytest.mark.asyncio
async def test_a_web_page_is_filed_under_the_fetch(tmp_path):
    seen: list[str] = []
    with (
        patch(f"{WEB_OPEN_PAGE}.create_agent"),
        patch(f"{WEB_OPEN_PAGE}.run_agent", new=_spy(seen)),
    ):
        assert await _summarize_web_content("# page", "https://example.com") == "answer"

    assert seen == [COMPONENT_WEB_FETCH]
    assert current_component() == COMPONENT_MAIN


@pytest.mark.asyncio
async def test_describing_an_attachment_is_filed_under_itself():
    seen: list[str] = []
    binary = BinaryContent(data=b"\x89PNG", media_type="image/png")
    with (
        patch(f"{DESCRIBE}.create_agent"),
        patch(f"{DESCRIBE}.run_agent", new=_spy(seen)),
        patch(f"{DESCRIBE}.resolve_configured_model", return_value="model"),
        patch(f"{DESCRIBE}.model_capabilities") as capabilities,
    ):
        capabilities.supports_modality.return_value = True
        assert (
            await describe_binary_attachment(binary, "openai:gpt-4o-mini") == "answer"
        )

    assert seen == [COMPONENT_ATTACHMENT]
    assert current_component() == COMPONENT_MAIN
