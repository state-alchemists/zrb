"""Completing a file path typed after ``@`` or a path-taking command."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any

from prompt_toolkit.completion import (
    CompleteEvent,
    Completion,
    PathCompleter,
)
from prompt_toolkit.document import Document

from zrb.config.config import CFG
from zrb.llm.presentation.ui.default.app.completion.caches import walk_recursive_files
from zrb.llm.presentation.ui.default.app.completion.fuzzy import complete_fuzzy


class FileCompleter:
    """Path-style input goes to `PathCompleter`; anything else is fuzzy-matched
    against the recursive file listing, unless that listing hit its cap."""

    def __init__(self) -> None:
        self._path_completer = PathCompleter(expanduser=True)
        self._file_cache: dict[str, Any] = {}

    def complete(
        self,
        text: str,
        complete_event: CompleteEvent,
        only_files: bool = False,
        display_meta: str | None = None,
    ) -> Iterable[Completion]:
        if _is_path_navigation(text):
            yield from self._complete_path(
                text, complete_event, only_files, display_meta
            )
            return
        files = walk_recursive_files(
            ".", CFG.LLM_MAX_COMPLETION_FILES, self._file_cache
        )
        if len(files) < CFG.LLM_MAX_COMPLETION_FILES:
            yield from complete_fuzzy(text, files, only_files, display_meta)
        else:
            yield from self._complete_path(
                text, complete_event, only_files, display_meta
            )

    def _complete_path(
        self,
        text: str,
        complete_event: CompleteEvent,
        only_files: bool,
        display_meta: str | None,
    ) -> Iterable[Completion]:
        document = Document(text=text, cursor_position=len(text))
        for completion in self._path_completer.get_completions(
            document, complete_event
        ):
            # PathCompleter marks directories with "/" on every platform.
            if only_files and completion.text.endswith(("/", os.sep)):
                continue
            if display_meta is None:
                yield completion
            else:
                yield Completion(
                    text=completion.text,
                    start_position=completion.start_position,
                    display=completion.display,
                    display_meta=display_meta,
                    style=completion.style,
                    selected_style=completion.selected_style,
                )


def _is_path_navigation(text: str) -> bool:
    # Windows drive paths ("C:\\", "C:/") and the bare "\\" root are path
    # prefixes too; on POSIX a leading backslash is an escape, not a root.
    if os.name == "nt" and (
        re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith("\\")
    ):
        return True
    return text.startswith(("/", ".", "~"))
