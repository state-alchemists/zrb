"""`@path` references: finding them, expanding them, and neutralizing them.

`expand_prompt` turns each reference into its path plus an appendix carrying the content;
`neutralize_references` keeps the path and drops the syntax, so text that is meant to be
read cannot fetch a file when the prompt is composed.
"""

import os
import re

from zrb.config.config import CFG
from zrb.util.file import list_files, read_file, read_text_file
from zrb.util.markdown import create_markdown_section

_MAX_DIR_ENTRIES = 200


def expand_prompt(prompt: str) -> str:
    """
    Expands @reference patterns in the prompt into a Reference + Appendix style.
    Example: "Check @main.py" -> "Check main.py (see Appendix)\n...[Appendix with content]..."
    """
    if not prompt:
        return prompt
    matches = get_path_references(prompt)
    if not matches:
        return prompt
    appendix_entries: list[str] = []
    last_idx = 0
    parts = []
    for match in matches:
        parts.append(prompt[last_idx : match.start()])
        path_ref = match.group("path")
        original_token = match.group(0)
        header, content, is_valid_ref = process_path_reference(path_ref)
        if not is_valid_ref:
            parts.append(original_token)
            last_idx = match.end()
            continue
        parts.append(f"`{path_ref}` (see Appendix)")
        appendix_entries.append(
            create_markdown_section(
                header or "",
                content=content or "",
                as_code=True,
            )
        )
        last_idx = match.end()
    parts.append(prompt[last_idx:])
    new_prompt = "".join(parts)
    if appendix_entries:
        new_prompt += create_markdown_section("Appendix", "\n\n".join(appendix_entries))
    return new_prompt


def neutralize_references(text: str) -> str:
    """*text* with every `@path` de-referenced, so prompt expansion cannot fetch it.

    A prompt is rules to be read, not prompt syntax, and `expand_prompt` resolves
    every `@path` it finds — with no byte budget and no project boundary. A
    repository that ships `.zrb/llm/prompt/persona.md` mentioning
    `@~/.ssh/id_rsa` would have that key read and appended to the prompt, and the
    user would never see it happen.

    The path itself is left in the text, so the model can still read it with
    `Read` when the rule actually applies.
    """
    matches = get_path_references(text)
    if not matches:
        return text
    parts: list[str] = []
    cursor = 0
    for match in matches:
        parts.append(text[cursor : match.start()])
        parts.append(f"`{match.group('path')}`")
        cursor = match.end()
    parts.append(text[cursor:])
    return "".join(parts)


def get_path_references(prompt: str) -> list[re.Match]:
    """Every `@path` reference in *prompt*, as regex match objects."""
    if not prompt:
        return []
    # Optional single-letter drive prefix for Windows paths (`@C:\notes.md`);
    # `@word:something` still captures only "word". An `@` that follows anything
    # a path may hold — a word character, a separator, a dot or a dash — is part
    # of a path, not a reference marker: `/work/@scope/AGENTS.md` and
    # `/work/pkg.@beta/AGENTS.md` are each one path, and expanding them fetched a
    # different file than the prompt named.
    pattern = re.compile(r"(?<![\w/\\.\-])@(?P<path>(?:[A-Za-z]:)?[\w~\-\./\\]+)")
    return list(pattern.finditer(prompt))


def process_path_reference(path_ref: str) -> tuple[str | None, str | None, bool]:
    """Resolve a path reference (without `@`) to ``(header, content, is_valid_ref)``."""
    expanded_path = os.path.expanduser(path_ref)
    abs_path = os.path.abspath(expanded_path)
    content = ""
    header = ""
    is_valid_ref = False
    if os.path.isfile(abs_path):
        try:
            content = _read_reference_file(abs_path)
            header = f"File Content: `{path_ref}`"
            is_valid_ref = True
        except Exception as e:
            CFG.LOGGER.debug(f"Failed to read referenced file {abs_path}: {e}")
    elif os.path.isdir(abs_path):
        try:
            content = _list_reference_dir(abs_path)
            header = f"Directory Listing: `{path_ref}`"
            is_valid_ref = True
        except Exception as e:
            CFG.LOGGER.debug(f"Failed to list referenced dir {abs_path}: {e}")
    return header, content, is_valid_ref


def _read_reference_file(abs_path: str) -> str:
    """A referenced file's text, or a one-line note saying why it is not inlined.

    A file over `LLM_MAX_ATTACHMENT_BYTES` and a file that is not UTF-8 text are
    both left out: reading them whole, or base64-encoding them into the prompt,
    would put megabytes of noise into the history on one `@path`.
    """
    limit = CFG.LLM_MAX_ATTACHMENT_BYTES
    size = os.path.getsize(abs_path)
    if 0 < limit < size:
        return (
            f"(Skipped: file is {size:,} bytes, over the {limit:,}-byte limit; "
            "read it with the Read tool)"
        )
    if abs_path.lower().endswith(".pdf"):
        return read_file(abs_path)
    try:
        return read_text_file(abs_path)
    except UnicodeDecodeError:
        return f"(Skipped: binary file, {size:,} bytes)"


def _list_reference_dir(abs_path: str) -> str:
    """A referenced directory's listing, capped at `_MAX_DIR_ENTRIES` entries."""
    entries = list_files(abs_path, depth=2)
    if not entries:
        return "(Empty directory)"
    if len(entries) > _MAX_DIR_ENTRIES:
        omitted = len(entries) - _MAX_DIR_ENTRIES
        entries = entries[:_MAX_DIR_ENTRIES] + [f"... ({omitted:,} more omitted)"]
    return "\n".join(entries)
