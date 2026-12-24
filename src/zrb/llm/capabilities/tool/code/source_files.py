"""Source files `AnalyzeCode` reads: which ones a directory walk selects, and their text."""

import os

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.sandbox import get_effective_sandbox_policy, is_read_allowed
from zrb.llm.capabilities.tool.file.observation import MAX_TEXT_FILE_BYTES
from zrb.util.file import matches_any_pattern

# Same shape as `tool/file/read.py`: six columns, then a tab. The extractor
# cites these numbers as `path:start-end`, which the main agent opens with Read.
_LINE_NUMBER_FORMAT = "{:>6}\t"


def get_file_metadatas(
    dir_path: str,
    extensions: list[str],
    include_patterns: list[str] | None,
    exclude_patterns: list[str],
    visible: set[str] | None = None,
) -> list[dict[str, str]]:
    """Return `{path, content}` for every matching file, sorted by path."""
    metadata_list = []
    for file_path, rel_path in collect_matching_files(
        dir_path, extensions, include_patterns, exclude_patterns, visible=visible
    ):
        try:
            metadata_list.append(
                {"path": rel_path, "content": read_numbered_content(file_path)}
            )
        except Exception as e:
            zrb_print(f"Error reading file {file_path}: {e}", plain=True)
    metadata_list.sort(key=lambda m: m["path"])
    return metadata_list


def collect_matching_files(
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
                if _is_selected_file(
                    file_path, rel_path, include_patterns, exclude_patterns, visible
                ):
                    matches.append((file_path, rel_path))
            except Exception as e:
                zrb_print(f"Error reading file {file_path}: {e}", plain=True)
    return matches


def read_numbered_content(file_path: str) -> str:
    """The file's text, numbered ``cat -n`` style, undecodable bytes dropped.

    The numbers are what the extractor cites; without them an answer can only
    point at a file, and the reader has to find the lines again.
    """
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        return _number_lines(f.read())


def _is_selected_file(
    file_path: str,
    rel_path: str,
    include_patterns: list[str] | None,
    exclude_patterns: list[str],
    visible: set[str] | None,
) -> bool:
    if not _passes_path_filters(rel_path, include_patterns, exclude_patterns, visible):
        return False
    if not _is_loadable_size(file_path):
        CFG.LOGGER.debug(
            f"analyze_code: skipped non-regular or oversized file: {file_path}"
        )
        return False
    if not is_read_allowed(file_path, get_effective_sandbox_policy()):
        # The gate judged the directory this call was given; a deny-read root
        # under it, or a symlink into one, must not reach the sub-agent.
        CFG.LOGGER.debug(
            f"analyze_code: skipped file denied by the sandbox: {file_path}"
        )
        return False
    return True


def _passes_path_filters(
    rel_path: str,
    include_patterns: list[str] | None,
    exclude_patterns: list[str],
    visible: set[str] | None,
) -> bool:
    """Whether *rel_path* passes the visibility, exclude and include filters."""
    if visible is not None and os.path.normpath(rel_path) not in visible:
        return False
    if matches_any_pattern(rel_path, exclude_patterns):
        return False
    if include_patterns and not matches_any_pattern(rel_path, include_patterns):
        return False
    return True


def _is_loadable_size(file_path: str) -> bool:
    """Whether *file_path* is a regular file small enough to read whole."""
    return (
        os.path.isfile(file_path) and os.path.getsize(file_path) <= MAX_TEXT_FILE_BYTES
    )


def _number_lines(text: str) -> str:
    return "".join(
        _LINE_NUMBER_FORMAT.format(number) + line
        for number, line in enumerate(text.splitlines(keepends=True), start=1)
    )
