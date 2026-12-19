"""Reading files as text, writing text back, and walking a directory tree.

A read either gives base64 for content that does not decode or raises, and the
two readers are kept apart so writing back can skip a binary file rather than
overwrite it. PDF extraction and the depth-limited, pattern-filtered walk are
here as well.
"""

import base64
import fnmatch
import os
import re
from pathlib import Path
from typing import Literal


def delete_file_quietly(file_path: str) -> None:
    """Delete *file_path* when it exists, ignoring a race or a permission error.

    Cleanup runs on paths that may already be gone, so a missing file is not a
    failure worth reporting.
    """
    try:
        os.remove(file_path)
    except OSError:
        pass


def read_file(file_path: str, replace_map: dict[str, str] | None = None) -> str:
    """Read *file_path* as text, then apply *replace_map* to the result.

    A PDF is read as its extracted text; any file that does not decode as UTF-8
    comes back base64-encoded instead of raising.
    """
    if replace_map is None:
        replace_map = {}
    abs_file_path = os.path.abspath(os.path.expanduser(file_path))
    is_pdf = abs_file_path.lower().endswith(".pdf")
    try:
        content = (
            _read_pdf_file_content(abs_file_path)
            if is_pdf
            else _read_text_file_content(abs_file_path)
        )
    except UnicodeDecodeError:
        # Binary file: hand back something lossless instead of raising.
        data = Path(abs_file_path).read_bytes()
        return base64.b64encode(data).decode("ascii")
    for key, val in replace_map.items():
        content = content.replace(key, val)
    return content


def read_text_file(file_path: str) -> str:
    """Read *file_path* as UTF-8 text.

    Unlike `read_file`, which hands binary content back as base64, this raises
    `UnicodeDecodeError`: use it where the text is written back, so a binary
    file is skipped rather than overwritten with its encoding.
    """
    return _read_text_file_content(os.path.abspath(os.path.expanduser(file_path)))


def write_file(
    file_path: str,
    content: str | list[str],
    mode: Literal["w", "wt", "tw", "a", "at", "ta", "x", "xt", "tx"] = "w",
):
    """Write *content* to *file_path* as UTF-8 in *mode*, creating its directory.

    A list of lines is joined with newlines; trailing newlines collapse to one.
    """
    if isinstance(content, list):
        content = "\n".join([line for line in content if line is not None])
    abs_file_path = os.path.abspath(os.path.expanduser(file_path))
    dir_path = os.path.dirname(abs_file_path)
    os.makedirs(dir_path, exist_ok=True)
    # Collapse trailing newlines to one, kept only if there was any.
    should_add_eol = content.endswith("\n")
    content = content.rstrip("\n")
    if should_add_eol:
        content += "\n"
    with open(abs_file_path, mode, encoding="utf-8") as f:
        f.write(content)


def list_files(
    path: str = ".",
    include_hidden: bool = False,
    depth: int = 3,
    excluded_patterns: list[str] | None = None,
) -> list[str]:
    abs_path = os.path.abspath(os.path.expanduser(path))
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"Path does not exist: {path}")
    return walk_files(abs_path, include_hidden, depth, excluded_patterns)


def walk_files(
    abs_path: str,
    include_hidden: bool = False,
    depth: int = 3,
    excluded_patterns: list[str] | None = None,
) -> list[str]:
    """Depth-limited, exclusion-filtered directory walk.

    `abs_path` must already exist; callers own the existence check.
    """
    if excluded_patterns is None:
        excluded_patterns = []
    all_files: list[str] = []
    if depth <= 0:
        depth = 1

    initial_depth = abs_path.rstrip(os.sep).count(os.sep)
    for root, dirs, files in os.walk(abs_path, topdown=True):
        current_depth = root.rstrip(os.sep).count(os.sep) - initial_depth
        if current_depth >= depth - 1:
            del dirs[:]

        dirs[:] = [
            d for d in dirs if _is_included_entry(d, include_hidden, excluded_patterns)
        ]

        for filename in files:
            if not _is_included_entry(filename, include_hidden, excluded_patterns):
                continue
            full_path = os.path.join(root, filename)
            rel_full_path = os.path.relpath(full_path, abs_path)
            if not matches_any_pattern(rel_full_path, excluded_patterns):
                all_files.append(rel_full_path)
    return sorted(all_files)


def _is_included_entry(
    name: str, include_hidden: bool, excluded_patterns: list[str]
) -> bool:
    return (include_hidden or not name.startswith(".")) and not matches_any_pattern(
        name, excluded_patterns
    )


def matches_any_pattern(name: str, patterns: list[str]) -> bool:
    """Whether `name`, or any single segment of it, fnmatches a pattern."""
    for pattern in patterns:
        if fnmatch.fnmatch(name, pattern):
            return True
        parts = re.split(rf"[{re.escape(os.path.sep)}/]", name)
        for part in parts:
            if fnmatch.fnmatch(part, pattern):
                return True
    return False


def _read_text_file_content(file_path: str) -> str:
    # `utf-8-sig` drops a leading BOM, which would otherwise hide a definition's
    # opening `---`; plain UTF-8 content reads identically.
    with open(file_path, "r", encoding="utf-8-sig") as f:
        return f.read()


def _read_pdf_file_content(file_path: str) -> str:
    # lazy: heavy third-party
    import pdfplumber
    from pdfplumber.pdf import PDF

    with pdfplumber.open(file_path) as pdf:
        pdf: PDF
        texts = []
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                texts.append(text)
        return "\n".join(texts)
