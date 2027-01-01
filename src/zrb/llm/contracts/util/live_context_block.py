"""Appending and splitting the trailing ``<live-context>`` block of a user turn.

``append_live_context`` and ``split_live_context`` are inverses and have no
dependencies, so the engine, the history formatter, replay and the web chat all
share them from here instead of reaching into ``prompt/``. ``add_hook_context``
puts a hook's ``additionalContext`` inside the block as a labelled section, so
it travels with the turn without being mistaken for the user's own words.

Two readers parse the block's text rather than call these functions, so a new
section or tag must reach them too: the git baseline
(``capabilities/prompt/live_context/context_git.py``) unwraps earlier blocks to
diff against, and the memory validator's ``_CONTAINER_TAGS``
(``contracts/memory/channel_guard.py``) refuses a claim that carries the tag.
"""

from __future__ import annotations

import re
from typing import Any

# `append_live_context` always appends the block last, after "\n\n" (or bare).
_LIVE_CONTEXT_BLOCK_RE = re.compile(
    r"\n\n(<live-context>.*</live-context>)\s*\Z", re.DOTALL
)


_LIVE_CONTEXT_CLOSE = "</live-context>"

# An opening or closing tag of the block or of a hook's section, in any case.
# Hook text carrying one could end the block early, and what followed would read
# to the model as the user's own words.
_CONTAINER_TAG_RE = re.compile(r"<(/?\s*(?:live|hook)-context\b)", re.IGNORECASE)


def _neutralize_container_tags(text: str) -> str:
    """*text* with the block's and the section's tags turned into plain text.

    Only those tags: hook text is often a note with code or markdown in it, which
    a full HTML escape would garble for the model.
    """
    return _CONTAINER_TAG_RE.sub(r"&lt;\1", text)


def add_hook_context(live_context: str, hook_context: str, source: str) -> str:
    """*live_context* with *hook_context* as a labelled section just inside its end.

    The section is ``<hook-context source="...">`` and sits after every other
    section, so the block still ends the turn and ``split_live_context`` still
    peels it off whole. With no block this turn (``""``), a block holding only
    the section is made. A falsy *hook_context* leaves *live_context* as it was.
    A ``<live-context>`` or ``<hook-context>`` tag inside *hook_context* is
    rendered as text, so the hook cannot close the section or the block early.
    """
    if not hook_context:
        return live_context
    text = _neutralize_container_tags(hook_context.strip())
    section = f'<hook-context source="{source}">\n{text}\n</hook-context>'
    stripped = live_context.rstrip()
    if stripped.endswith(_LIVE_CONTEXT_CLOSE):
        body = stripped[: -len(_LIVE_CONTEXT_CLOSE)].rstrip("\n")
        return f"{body}\n{section}\n{_LIVE_CONTEXT_CLOSE}"
    # No block (or one that is not ours): the section opens a block of its own.
    opening = f"{live_context.rstrip()}\n" if live_context.strip() else ""
    return f"<live-context>\n{opening}{section}\n{_LIVE_CONTEXT_CLOSE}"


def append_live_context(prompt_content: Any, live_context: str) -> Any:
    """Append the ``<live-context>`` block to the end of the current user turn.

    Accepts a ``str``, a multimodal ``list`` or ``None``; a falsy
    *live_context* is a no-op. Inverse of ``split_live_context``.
    """
    if not live_context:
        return prompt_content
    if prompt_content is None:
        return live_context
    if isinstance(prompt_content, str):
        return f"{prompt_content}\n\n{live_context}"
    if isinstance(prompt_content, list):
        return [*prompt_content, live_context]
    return prompt_content


def split_live_context(content: str) -> tuple[str, str | None]:
    """Split a trailing ``<live-context>`` block off a stored user message for display.

    Returns ``(message_text, live_context_block)``; the block is ``None`` (and
    *content* unchanged) when there is none.
    """
    if not content or "<live-context>" not in content:
        return content, None
    match = _LIVE_CONTEXT_BLOCK_RE.search(content)
    if not match:
        # No leading blank line (e.g. the block was the entire prompt).
        idx = content.find("<live-context>")
        if content[idx:].rstrip().endswith("</live-context>"):
            return content[:idx].rstrip(), content[idx:].rstrip()
        return content, None
    return content[: match.start()].rstrip(), match.group(1)
