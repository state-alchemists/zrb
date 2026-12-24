"""`AnalyzeFile`: answers one question about one file with its own model call.

Reads the file, clips it to the configured threshold, and runs a `file_extractor`
agent over it, billed to this tool rather than to the turn. Images are refused.
Reading a range you can name is `Read`'s job, and grepping for content is `Grep`'s.
"""

import os
from typing import Annotated

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.file.read import read_file
from zrb.llm.capabilities.tool.file.search import search_files
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.config.limiter import get_run_llm_limiter
from zrb.llm.contracts.config.model_resolver import resolve_configured_model
from zrb.llm.contracts.shared.agent_runner import create_agent, run_agent
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.contracts.shared.usage_log import COMPONENT_ANALYZE_FILE, usage_component
from zrb.llm.contracts.util.attachment import get_media_type


@requires_purpose
async def analyze_file(
    path: Annotated[str, Field(description="File to analyze.")],
    query: Annotated[str, Field(description="What to find or answer.")],
    purpose: Purpose = "",
) -> str:
    """
    Answers a question about one file using an LLM sub-agent. Slow and
    resource-intensive: it reads the file and runs its own model call.

    Use it when the answer needs the whole file and neither Grep nor a range of
    Read can give it; when you can name the lines, Read them. The answer cites
    ``path:start-end`` and quotes the lines, so open that range with Read before
    you rely on it. Images are refused; Read one instead.
    """
    abs_path = resolve_worktree_path(path)
    if not os.path.exists(abs_path):
        return (
            f"Error: File not found: {path}. "
            "[SYSTEM SUGGESTION]: Check the path; use LS to see what exists "
            "nearby."
        )

    # By path, not by Read's result: for a text-only model Read returns an
    # image's description as a plain string, which is not the file's text.
    media_type = get_media_type(abs_path)
    if media_type is not None and media_type.startswith("image/"):
        return (
            f"Error: {path} is an image. [SYSTEM SUGGESTION]: AnalyzeFile "
            "analyzes text; Read the image to see it."
        )

    # Text for any non-image path; str() only narrows Read's return type.
    content = str(await read_file(abs_path))
    if content.startswith("Error:"):
        return content

    return await _run_file_extractor(abs_path, query, content, media_type)


async def _run_file_extractor(
    abs_path: str, query: str, content: str, media_type: str | None
) -> str:
    char_limit = CFG.LLM_FILE_ANALYSIS_TOKEN_THRESHOLD * 4
    clipped_content = _clip_numbered(content, char_limit)

    # A PDF's line breaks come from extraction, not the document, so Read hands
    # it back unnumbered. Naming that case keeps the extractor from inventing
    # line numbers the reader could never open.
    content_label = (
        "PDF text (unnumbered)" if media_type == "application/pdf" else "File Content"
    )
    agent = create_agent(
        model=resolve_configured_model(),
        system_prompt=get_prompt("file_extractor"),
        tools=[read_file, search_files],
        resolve_model=False,
    )
    user_message = f"""
    Instruction: {query}
    File Path: {abs_path}
    {content_label}:
    ```
    {clipped_content}
    ```
    """
    # The extraction is its own run, not part of the turn that asked for it:
    # tagged so `/usage` bills it to this tool instead of to the conversation.
    with usage_component(COMPONENT_ANALYZE_FILE):
        result, _ = await run_agent(
            agent=agent,
            message=user_message,
            message_history=[],
            limiter=get_run_llm_limiter(),
        )
    return str(result)


def _clip_numbered(text: str, max_chars: int) -> str:
    """Clip ``Read``'s output to ``max_chars`` of file content.

    The ``cat -n`` prefix is not counted against the budget; a line with no
    tab counts at full length.
    """
    kept: list[str] = []
    total = 0
    for line in text.splitlines(keepends=True):
        _, tab, payload = line.partition("\t")
        total += len(payload) if tab else len(line)
        if total > max_chars and kept:
            kept.append("\n...[TRUNCATED]")
            break
        kept.append(line)
    return "".join(kept)


tag(analyze_file, Capability.READ)
