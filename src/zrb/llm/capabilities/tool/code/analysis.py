"""`AnalyzeCode`: answers a question about a directory of code with its own agent.

Collects the files a pattern selects, takes LSP symbols and diagnostics first when it
is asked to, fits each file's payload into a token budget, and runs the analysis agent
over what is left, billed to this tool. One file's question is `AnalyzeFile`'s job.
"""

import asyncio
import json
import os
from typing import Annotated, cast

from pydantic import Field

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.lsp.manager.manager import lsp_manager
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.sandbox import (
    get_effective_sandbox_policy,
    is_read_allowed,
)
from zrb.llm.capabilities.tool.code.constants import (
    DEFAULT_EXTENSIONS,
    LSP_SUPPORTED_EXTENSIONS,
)
from zrb.llm.capabilities.tool.file import DEFAULT_EXCLUDED_PATTERNS
from zrb.llm.capabilities.tool.file.observation import MAX_TEXT_FILE_BYTES
from zrb.llm.capabilities.tool.git_visible import git_visible_files
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.config.limiter import get_run_llm_limiter
from zrb.llm.contracts.config.model_resolver import resolve_configured_model
from zrb.llm.contracts.shared.agent_runner import create_agent, run_agent
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.contracts.shared.usage_log import COMPONENT_ANALYZE_CODE, usage_component
from zrb.util.file import matches_any_pattern


async def get_lsp_context(file_path: str, abs_dir: str) -> dict | None:
    """Return a file's LSP symbols and diagnostics, or None when LSP has neither."""
    try:
        full_path = os.path.join(abs_dir, file_path)
        symbols_result = await lsp_manager.get_document_symbols(full_path)
        diagnostics_result = await lsp_manager.get_diagnostics(full_path)

        if not symbols_result.get("found") and not diagnostics_result.get("found"):
            return None

        context = {
            "path": file_path,
            "lsp_symbols": [],
            "lsp_diagnostics": [],
        }

        if symbols_result.get("found"):
            for sym in symbols_result.get("symbols", [])[:50]:
                context["lsp_symbols"].append(
                    {
                        "name": sym.get("name"),
                        "kind": sym.get("kind"),
                        "line": sym.get("line"),
                    }
                )

        if diagnostics_result.get("found") and diagnostics_result.get("count", 0) > 0:
            for diag in diagnostics_result.get("diagnostics", [])[:20]:
                context["lsp_diagnostics"].append(
                    {
                        "severity": diag.get("severity"),
                        "message": diag.get("message"),
                        "line": diag.get("line"),
                    }
                )

        return context

    except Exception as e:
        # None makes the caller fall back to reading the file.
        zrb_print(f"  LSP context error for {file_path}: {e}", plain=True)
        return None


@requires_purpose
async def analyze_code(
    path: Annotated[str, Field(description="Directory to analyze.")],
    query: Annotated[
        str,
        Field(description='A specific question ("how is auth implemented?").'),
    ],
    file_pattern: Annotated[
        str, Field(description="Glob to limit scope, e.g. `*.py`.")
    ] = "",
    exclude_patterns: Annotated[
        list[str] | None,
        Field(description="Globs to skip; default .git, node_modules, etc."),
    ] = None,
    use_lsp: Annotated[
        bool, Field(description="Use LSP for token-efficient pre-analysis.")
    ] = True,
    gitignore: Annotated[
        bool, Field(description="Skip files .gitignore excludes.")
    ] = True,
    purpose: Purpose = "",
) -> str:
    """
    Answers a question about a directory by reading it with an LLM sub-agent.
    Slow and resource-intensive — a full pass over every matched file, billed
    as its own model run.

    Reach for this only when the answer genuinely spans many files and you
    cannot name them: "how is auth implemented across this service?". When you
    can name the files, Read them; when the question is "where is X?", Grep.
    Either is faster and cheaper than this tool by a wide margin.

    An unscoped run over a large repository is the most expensive call
    available to you.

    The answer is a summary written by another model from the files it read,
    with ``path:start-end`` beside every claim. Treat it as a lead, not as
    evidence: open those ranges with Read before you change code or report a
    finding on the strength of it.
    """
    abs_path = resolve_worktree_path(path)
    if not os.path.exists(abs_path):
        return (
            f"Error: Path not found: {path}. "
            "[SYSTEM SUGGESTION]: Check the path; use LS to see what exists "
            "nearby."
        )

    extensions = DEFAULT_EXTENSIONS
    exclude_patterns = (
        exclude_patterns if exclude_patterns is not None else DEFAULT_EXCLUDED_PATTERNS
    )

    include_patterns = None
    if file_pattern:
        if file_pattern.startswith("*."):
            ext = file_pattern[2:]
            if ext in extensions:
                extensions = [ext]
            else:
                include_patterns = [file_pattern]
        else:
            include_patterns = [file_pattern]

    available_servers = lsp_manager.list_available_servers() if use_lsp else None
    visible = git_visible_files(abs_path) if gitignore else None
    if available_servers:
        zrb_print(
            f"  🔍 LSP enabled (servers: {list(available_servers.keys())})",
            plain=True,
        )
        file_metadatas = await _get_file_metadatas_with_lsp(
            abs_path, extensions, include_patterns, exclude_patterns, visible=visible
        )
    else:
        if use_lsp:
            zrb_print("  📄 LSP not available, using file reading", plain=True)
        file_metadatas = get_file_metadatas(
            abs_path, extensions, include_patterns, exclude_patterns, visible=visible
        )

    if not file_metadatas:
        return "No files found matching the criteria. [SYSTEM SUGGESTION]: Try using a different file_pattern or check if the directory contains code files."

    zrb_print(f"\n  📝 Extraction ({len(file_metadatas)} files)", plain=True)

    extraction_token_threshold = CFG.LLM_REPO_ANALYSIS_EXTRACTION_TOKEN_THRESHOLD
    extracted_infos = await extract_info(
        file_metadatas=cast(list[dict[str, str | dict]], file_metadatas),
        query=query,
        token_limit=extraction_token_threshold,
    )

    if not extracted_infos:
        return "No information could be extracted from the files. [SYSTEM SUGGESTION]: Try rephrasing your query to be more specific about what you're looking for."

    if len(extracted_infos) == 1:
        return extracted_infos[0]

    return await _summarize_to_one(
        extracted_infos,
        query,
        CFG.LLM_REPO_ANALYSIS_SUMMARIZATION_TOKEN_THRESHOLD,
    )


# Same shape as `tool/file/read.py`: six columns, then a tab. The extractor
# cites these numbers as `path:start-end`, which the main agent opens with Read.
_LINE_NUMBER_FORMAT = "{:>6}\t"

# What closes a chunk cut to fit the summarizer's budget.
_TRUNCATED = "\n...[TRUNCATED]"

# Files whose LSP symbols are requested at once.
LSP_CONCURRENCY = 8


def get_file_metadatas(
    dir_path: str,
    extensions: list[str],
    include_patterns: list[str] | None,
    exclude_patterns: list[str],
    visible: set[str] | None = None,
) -> list[dict[str, str]]:
    """Return `{path, content}` for every matching file, sorted by path."""
    metadata_list = []
    for file_path, rel_path in _collect_matching_files(
        dir_path, extensions, include_patterns, exclude_patterns, visible=visible
    ):
        try:
            metadata_list.append(
                {"path": rel_path, "content": _read_content(file_path)}
            )
        except Exception as e:
            zrb_print(f"Error reading file {file_path}: {e}", plain=True)
    metadata_list.sort(key=lambda m: m["path"])
    return metadata_list


async def extract_info(
    file_metadatas: list[dict[str, str | dict]],
    query: str,
    token_limit: int,
) -> list[str]:
    agent = create_agent(
        model=resolve_configured_model(),
        system_prompt=get_prompt("repo_extractor"),
        resolve_model=False,
    )

    extracted_infos = []
    content_buffer = []
    current_token_count = 0

    # Estimated token overhead of the prompt template.
    base_overhead = 100

    for metadata in file_metadatas:
        path = metadata.get("path", "")

        if "lsp_symbols" in metadata:
            payload = {
                "path": path,
                "symbols": metadata.get("lsp_symbols", []),
                "diagnostics": metadata.get("lsp_diagnostics", []),
                "note": "LSP semantic context - symbol names, types, and locations",
            }
        else:
            payload = {"path": path, "content": metadata.get("content", "")}

        # An oversized file could exceed the per-minute token budget, which the
        # rate limiter would never admit, so truncate it to fit.
        content, file_tokens = _fit_file_payload(payload, token_limit - base_overhead)

        if current_token_count + file_tokens + base_overhead > token_limit:
            if content_buffer:
                await run_repo_agent(
                    agent, query, content_buffer, "files", extracted_infos
                )

            content_buffer = [content]
            current_token_count = file_tokens
        else:
            content_buffer.append(content)
            current_token_count += file_tokens

    if content_buffer:
        await run_repo_agent(agent, query, content_buffer, "files", extracted_infos)

    return extracted_infos


async def run_repo_agent(agent, query, content, content_key, output_list):
    """Run a stateless repo-analysis agent and append its result.

    `content_key` is "files" for the extractor (list of JSON strings) or
    "extracted_info" for the summarizer (single string buffer).
    """
    prompt_data = {"main_assistant_query": query, content_key: content}
    message = json.dumps(prompt_data)
    # One repository pass is several runs — a batch per extractor call, a buffer
    # per summarizer call — and each is its own bill: tagged, `/usage` reports
    # what a pass cost instead of folding it into the conversation's rounds.
    with usage_component(COMPONENT_ANALYZE_CODE):
        result, _ = await run_agent(
            agent=agent,
            message=message,
            message_history=[],
            limiter=get_run_llm_limiter(),
        )
    output_list.append(str(result))


async def _summarize_to_one(infos: list[str], query: str, token_limit: int) -> str:
    """Fold *infos* into one answer, a pass at a time."""
    while len(infos) > 1:
        zrb_print(f"\n  📝 Summarization ({len(infos)} chunks)", plain=True)
        next_infos = await _summarize_info(
            extracted_infos=infos, query=query, token_limit=token_limit
        )
        if len(next_infos) >= len(infos):
            # `_summarize_info` pairs chunks, so this is a count it cannot reach
            # unless token counts disagree. Another pass would bill the same
            # work again for the same count, forever.
            return "\n\n".join(next_infos)
        infos = next_infos
    return infos[0]


def _should_include_file(
    rel_path: str,
    include_patterns: list[str] | None,
    exclude_patterns: list[str],
    visible: set[str] | None,
) -> bool:
    """Whether *rel_path* passes the visibility, exclude and include filters.

    The sandbox check stays in the walker: it needs the absolute path, and its
    skip is worth a log line.
    """
    if visible is not None and os.path.normpath(rel_path) not in visible:
        return False
    if matches_any_pattern(rel_path, exclude_patterns):
        return False
    if include_patterns and not matches_any_pattern(rel_path, include_patterns):
        return False
    return True


def _collect_matching_files(
    dir_path: str,
    extensions: list[str],
    include_patterns: list[str] | None,
    exclude_patterns: list[str],
    visible: set[str] | None = None,
) -> list[tuple[str, str]]:
    """Return `(file_path, rel_path)` for every file passing the
    extension/include/exclude filters; filter errors are logged and skipped.

    *visible* is git's view of the tree (`git_visible_files`), relative to
    *dir_path*; ``None`` means the directory is not a checkout and nothing is
    filtered on it.
    """
    matches: list[tuple[str, str]] = []
    for root, dirs, files in os.walk(dir_path):
        dirs[:] = [
            d for d in dirs if not any(pattern in d for pattern in exclude_patterns)
        ]
        files.sort()
        for file in files:
            if not any(file.endswith(f".{ext}") for ext in extensions):
                continue
            file_path = os.path.join(root, file)
            try:
                rel_path = os.path.relpath(file_path, dir_path)
                if not _should_include_file(
                    rel_path, include_patterns, exclude_patterns, visible
                ):
                    continue
                if not _is_loadable_size(file_path):
                    CFG.LOGGER.debug(
                        f"analyze_code: skipped non-regular or oversized file: {file_path}"
                    )
                    continue
                if not is_read_allowed(file_path, get_effective_sandbox_policy()):
                    # The gate judged the directory this call was given; a
                    # deny-read root under it — or a symlink into one — must not
                    # reach the sub-agent that reads these files.
                    CFG.LOGGER.debug(
                        f"analyze_code: skipped file denied by the sandbox: {file_path}"
                    )
                    continue
                matches.append((file_path, rel_path))
            except Exception as e:
                zrb_print(f"Error reading file {file_path}: {e}", plain=True)
    return matches


def _is_loadable_size(file_path: str) -> bool:
    """Whether *file_path* is a regular file small enough to read whole."""
    return (
        os.path.isfile(file_path) and os.path.getsize(file_path) <= MAX_TEXT_FILE_BYTES
    )


def _read_content(file_path: str) -> str:
    """The file's text, numbered ``cat -n`` style, undecodable bytes dropped.

    The numbers are what the extractor cites; without them an answer can only
    point at a file, and the reader has to find the lines again.
    """
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        return _number_lines(f.read())


def _number_lines(text: str) -> str:
    """Prefix each line ``cat -n`` style, so the extractor can cite a range."""
    return "".join(
        _LINE_NUMBER_FORMAT.format(number) + line
        for number, line in enumerate(text.splitlines(keepends=True), start=1)
    )


async def _get_file_metadatas_with_lsp(
    dir_path: str,
    extensions: list[str],
    include_patterns: list[str] | None,
    exclude_patterns: list[str],
    visible: set[str] | None = None,
) -> list[dict[str, str | dict]]:
    """Like `get_file_metadatas`, but uses LSP symbols where available and
    falls back to file content otherwise."""
    metadata_list = []
    lsp_tasks = []
    file_paths = []

    for file_path, rel_path in _collect_matching_files(
        dir_path, extensions, include_patterns, exclude_patterns, visible=visible
    ):
        try:
            file_ext = os.path.splitext(file_path)[1].lower()
            if file_ext in LSP_SUPPORTED_EXTENSIONS:
                lsp_tasks.append(get_lsp_context(rel_path, dir_path))
                file_paths.append(rel_path)
            else:
                metadata_list.append(
                    {"path": rel_path, "content": _read_content(file_path)}
                )

        except Exception as e:
            zrb_print(f"Error reading file {file_path}: {e}", plain=True)

    if lsp_tasks:
        zrb_print(f"  🔍 LSP analysis ({len(lsp_tasks)} files)", plain=True)
        # A request per file at once would flood the language servers.
        gate = asyncio.Semaphore(LSP_CONCURRENCY)

        async def _bounded(task):
            async with gate:
                return await task

        lsp_results = await asyncio.gather(
            *(_bounded(task) for task in lsp_tasks), return_exceptions=True
        )

        for rel_path, lsp_result in zip(file_paths, lsp_results):
            if isinstance(lsp_result, dict) and lsp_result.get("lsp_symbols"):
                metadata_list.append(lsp_result)
            else:
                try:
                    metadata_list.append(
                        {
                            "path": rel_path,
                            "content": _read_content(os.path.join(dir_path, rel_path)),
                        }
                    )
                except Exception as e:
                    CFG.LOGGER.debug(
                        f"analyze_code: skipped unreadable file {rel_path}: {e}"
                    )

    metadata_list.sort(key=lambda m: m["path"])
    return metadata_list


def _fit_file_payload(payload: dict, budget: int) -> tuple[str, int]:
    """Serialize a per-file payload to fit ``budget``; returns ``(json, tokens)``.

    Truncates the dominant field before serializing, so the JSON stays valid.
    """
    limiter = get_run_llm_limiter()
    content = json.dumps(payload)
    tokens = limiter.count_tokens(content)
    if tokens <= budget:
        return content, tokens
    key = "content" if "content" in payload else "symbols"
    text = payload[key] if isinstance(payload[key], str) else json.dumps(payload[key])
    envelope = limiter.count_tokens(json.dumps({**payload, key: ""}))
    text = limiter.truncate_text(text, max(budget - envelope, 1))
    if key == "content":
        text = _remove_partial_last_line(text)
    content = json.dumps({**payload, key: text + "\n...[TRUNCATED]"})
    return content, limiter.count_tokens(content)


def _remove_partial_last_line(text: str) -> str:
    """Keep whole lines only, so a cut never lands inside one.

    The extractor quotes what it is given under a line number, and a numbered
    line cut in half is a citation the reader cannot reproduce. A file with no
    newline at all keeps its slice: the line exists, and the quote is a prefix
    of it.
    """
    head, newline, _tail = text.rpartition("\n")
    return head + newline if newline else text


async def _summarize_info(
    extracted_infos: list[str],
    query: str,
    token_limit: int,
) -> list[str]:
    agent = create_agent(
        model=resolve_configured_model(),
        system_prompt=get_prompt("repo_summarizer"),
        resolve_model=False,
    )

    limiter = get_run_llm_limiter()
    summarized_infos = []
    content_buffer = ""
    base_overhead = 100
    # Half the room, less the truncation marker and the joining newline: any two
    # chunks then fit one buffer, so a pass at least halves the chunk count and
    # the loop in `analyze_code` ends. Without it, chunks over half the limit
    # never pair up and every pass returns as many chunks as it was given.
    chunk_budget = max(
        (token_limit - base_overhead) // 2 - limiter.count_tokens(_TRUNCATED) - 2, 1
    )

    for info in extracted_infos:
        if limiter.count_tokens(info) > chunk_budget:
            info = limiter.truncate_text(info, chunk_budget) + _TRUNCATED
        if limiter.count_tokens(content_buffer + info) + base_overhead > token_limit:
            if content_buffer:
                await run_repo_agent(
                    agent, query, content_buffer, "extracted_info", summarized_infos
                )
            content_buffer = info
        else:
            content_buffer += info + "\n"

    if content_buffer:
        await run_repo_agent(
            agent, query, content_buffer, "extracted_info", summarized_infos
        )

    return summarized_infos


analyze_code.__name__ = "AnalyzeCode"
tag(analyze_code, Capability.READ)
