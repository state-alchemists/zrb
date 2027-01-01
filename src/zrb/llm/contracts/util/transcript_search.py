"""Search the recorded conversations: matches read out of the transcript files.

A derived index would answer faster and would be a second store. A conversation
recorded after the index was built is missing from it; a transcript the history
manager pruned or rewrote leaves a row pointing at nothing; and the two disagree
without saying so. The transcripts are the record, so a search reads them when it
is called and writes nothing back.

What is searched is the conversation as the file holds it: the person's prompt, the
reply, the model's thinking, every tool call and every tool result, each labelled
by kind. The system prompt a request carries is not an exchange and is not
searched. A file that fails to parse is skipped and counted rather than raised —
these files belong to the user, one truncated write must not hide the other
hundred conversations, and the caller is told how many were left out.

The sources are the transcripts in the history root and in `subagent/{agent}/`.
`verbatim/` (the summarizer's markdown copies of the same conversations) and
`backups/` (a previous save of a file still in the root) are not searched: they
repeat text already read, in another shape, and would report one exchange twice.
The result names both, so the omission is stated rather than silent.

Matching is whole words, not substrings and not meaning: `api` does not match
`capital`, and a reply that paraphrases the query is a miss. Every word of the
query must appear in one part, in any order and any case. Whole words keep a
common fragment from matching every transcript; the cost is that the caller has to
say the words the text actually uses.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache

from zrb.config.config import CFG
from zrb.llm.contracts.util.subagent_session_naming import (
    SUBAGENT_HISTORY_SUBDIR,
    subagent_only_directories,
)

DEFAULT_LIMIT = 10
# A transcript search is a lookup, not a report: past this many lines the caller is
# better served by a narrower query than by a longer window.
MAX_LIMIT = 50

# How much of a matching part a result quotes. Long enough to recognize the
# exchange, short enough that ten of them fit one turn.
SNIPPET_CHARS = 240

TRANSCRIPT_SUFFIX = ".json"

_MIN_UTC = datetime.min.replace(tzinfo=timezone.utc)
_SKIP_LIST_DICT_KEYS = frozenset(
    {"data", "kind", "media_type", "type", "identifier", "vendor_metadata", "format"}
)

SOURCE_SESSION = "session"
SOURCE_SUBAGENT = "subagent"

# Stated in every result, because a source left out in silence reads as "the
# conversation never said it".
SOURCES_NOTE = (
    "Searched: session and subagent transcripts in the history directory. "
    "Not searched: verbatim/ (the same conversations as markdown) and backups/ "
    "(previous saves of the same files)."
)

# The part kinds a conversation is made of, and the word a result calls each. A
# kind not listed here is still searched and labelled with its own name: the file
# format can grow a part, and dropping one would be the silent omission this
# module exists to avoid.
PART_KIND_NAMES = {
    "user-prompt": "user",
    "text": "reply",
    "thinking": "thinking",
    "tool-call": "tool call",
    "tool-return": "tool result",
    "retry-feedback": "retry",
}


@dataclass(frozen=True)
class Exchange:
    """One matching part: which conversation, where it sits, and what it said."""

    session: str
    path: str
    source: str
    index: int
    kind: str
    timestamp: str
    snippet: str

    def line(self) -> str:
        stamps = " @ ".join(stamp for stamp in (self.kind, self.timestamp) if stamp)
        head = f"{self.session} #{self.index}"
        if stamps:
            head = f"{head} ({stamps})"
        return f"{head} [{self.path}] — {self.snippet}"


@dataclass(frozen=True)
class SearchResult:
    """What a search found, and what it had to leave out."""

    query: str
    exchanges: tuple[Exchange, ...]
    matched: int
    scanned: int
    skipped: tuple[str, ...]

    @property
    def is_truncated(self) -> bool:
        """Whether more exchanges matched than this result carries."""
        return self.matched > len(self.exchanges)


def terms(query: str) -> list[str]:
    """The distinct words of *query*, lowercased, in the order they were written.

    No word is dropped as insignificant: the caller wrote the query, and a word
    silently ignored widens the search past what it asked for. A word said twice
    is one requirement, so it is kept once.
    """
    words = [word for word in query.lower().split() if word]
    return list(dict.fromkeys(words))


def search(
    query: str, limit: int = DEFAULT_LIMIT, history_dir: str | None = None
) -> SearchResult:
    """The newest *limit* exchanges in *history_dir* that say every word of *query*.

    *limit* is cut to `MAX_LIMIT` rather than refused: a caller asking for a
    hundred lines gets the most this tool will spend on one answer, and the result
    says how many matched. *history_dir* defaults to `CFG.LLM_HISTORY_DIR`, read
    here rather than at import so a changed setting applies to the next call.
    """
    words = terms(query)
    if not words:
        return SearchResult(query=query, exchanges=(), matched=0, scanned=0, skipped=())
    patterns = tuple(_word_pattern(word) for word in words)
    root = os.path.expanduser(history_dir or CFG.LLM_HISTORY_DIR)
    matches: list[Exchange] = []
    skipped: list[str] = []
    paths = transcript_paths(root)
    for relative_path, source in paths:
        messages = _read_messages(os.path.join(root, relative_path))
        if messages is None:
            skipped.append(relative_path)
            continue
        matches.extend(_file_matches(messages, relative_path, source, patterns))
    matches.sort(key=_newest_first, reverse=True)
    return SearchResult(
        query=query,
        exchanges=tuple(matches[: _bounded_limit(limit)]),
        matched=len(matches),
        scanned=len(paths),
        skipped=tuple(skipped),
    )


def format_result(result: SearchResult) -> str:
    """The result as the model reads it: what was found, what was left out, then hits."""
    if not result.matched:
        return "\n".join(
            [
                f"No exchange in {result.scanned} transcript(s) says every word of "
                f"{result.query!r} as a whole word.",
                *_skipped_lines(result),
                SOURCES_NOTE,
            ]
        )
    head = (
        f"{len(result.exchanges)} of {result.matched} exchange(s) for "
        f"{result.query!r}, newest first:"
        if result.is_truncated
        else f"{result.matched} exchange(s) for {result.query!r}, newest first:"
    )
    return "\n".join(
        [
            head,
            *_truncated_lines(result),
            *_skipped_lines(result),
            SOURCES_NOTE,
            *(exchange.line() for exchange in result.exchanges),
        ]
    )


def transcript_paths(history_dir: str) -> list[tuple[str, str]]:
    """Every searched transcript in *history_dir* as (relative path, source label).

    Sorted by relative path, so the order a search reads them in does not depend
    on what the filesystem happens to list first. A missing or unreadable
    directory is no transcripts, not an error: zrb can run before the first
    conversation is saved.
    """
    paths: list[tuple[str, str]] = [
        (name, SOURCE_SESSION) for name in _transcript_names(history_dir)
    ]
    for directory in subagent_only_directories(history_dir):
        agent_name = os.path.basename(directory)
        source = f"{SOURCE_SUBAGENT} {agent_name}"
        paths.extend(
            (
                os.path.join(SUBAGENT_HISTORY_SUBDIR, agent_name, name),
                source,
            )
            for name in _transcript_names(directory)
        )
    paths.sort()
    return paths


def _bounded_limit(limit: int) -> int:
    """*limit* as this tool spends it: never negative, never above `MAX_LIMIT`."""
    return max(0, min(limit, MAX_LIMIT))


def _transcript_names(directory: str) -> list[str]:
    """The `*.json` file names directly in *directory*, or ``[]`` if it cannot be read."""
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return sorted(name for name in names if name.endswith(TRANSCRIPT_SUFFIX))


def _read_messages(path: str) -> list[object] | None:
    """The messages *path* holds, or ``None`` when the file is not a readable list.

    ``None`` rather than an exception: the search continues over the other files
    and reports the count, because a history whose whole answer is one bad file
    would fail the turn that asked for the other hundred conversations.
    """
    try:
        with open(path, encoding="utf-8") as file:
            messages = json.load(file)
    except (OSError, ValueError):
        return None
    return messages if isinstance(messages, list) else None


def _file_matches(
    messages: list[object],
    relative_path: str,
    source: str,
    patterns: tuple[re.Pattern[str], ...],
) -> list[Exchange]:
    """Every exchange in *messages* that says all of *patterns*, in file order."""
    session = os.path.basename(relative_path).removesuffix(TRANSCRIPT_SUFFIX)
    found: list[Exchange] = []
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        parts = message.get("parts")
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("part_kind") == "system-prompt":
                continue
            text = _part_text(part)
            if not text or not all(
                pattern.search(text.lower()) for pattern in patterns
            ):
                continue
            found.append(
                Exchange(
                    session=session,
                    path=relative_path,
                    source=source,
                    index=index,
                    kind=_part_kind_name(part),
                    timestamp=_part_timestamp(part, message),
                    snippet=_snippet(text, patterns),
                )
            )
    return found


def _part_text(part: dict[str, object]) -> str:
    """The text of *part*, whether it holds prose, a tool call's arguments or a result.

    A multimodal list extracts only text items and non-binary string fields so
    inline images or base64 payloads are skipped instead of dumped as JSON. A
    tool result dict is still written back as JSON so a reply named only inside
    a structured result is found.
    """
    content = part.get("content")
    if content is None:
        content = part.get("args")
    if isinstance(content, str):
        return "" if _is_data_uri(content) else content
    if content is None or _is_binary_payload(content):
        return ""
    if isinstance(content, list):
        return _extract_list_text(content)
    try:
        return json.dumps(content, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(content)


def _is_data_uri(text: str) -> bool:
    return text.lstrip().lower().startswith("data:")


def _is_binary_payload(item: object) -> bool:
    if isinstance(item, dict):
        if item.get("kind") == "binary":
            return True
        return "data" in item and "media_type" in item
    if getattr(item, "kind", None) == "binary":
        return True
    return hasattr(item, "data") and hasattr(item, "media_type")


def _extract_list_text(items: list[object]) -> str:
    chunks = [chunk for item in items if (chunk := _extract_item_text(item))]
    return "\n".join(chunks)


def _extract_item_text(item: object) -> str:
    if isinstance(item, str):
        return "" if _is_data_uri(item) else item
    if _is_binary_payload(item) or not isinstance(item, dict):
        return ""
    for key in ("text", "content"):
        value = item.get(key)
        if isinstance(value, str):
            return "" if _is_data_uri(value) else value
    parts = [
        value
        for key, value in item.items()
        if key not in _SKIP_LIST_DICT_KEYS
        and isinstance(value, str)
        and value
        and not _is_data_uri(value)
    ]
    return " ".join(parts)


def _part_kind_name(part: dict[str, object]) -> str:
    """The word a result calls *part*'s kind, or the kind as the file spells it."""
    kind = str(part.get("part_kind") or "part")
    name = PART_KIND_NAMES.get(kind, kind)
    tool_name = part.get("tool_name")
    if kind == "tool-call" and isinstance(tool_name, str) and tool_name:
        return f"{name} {tool_name}"
    return name


def _part_timestamp(part: dict[str, object], message: dict[str, object]) -> str:
    """When *part* happened: its own stamp, else its message's, else nothing."""
    for holder in (part, message):
        stamp = holder.get("timestamp")
        if isinstance(stamp, str) and stamp:
            return stamp
    return ""


def _snippet(text: str, patterns: tuple[re.Pattern[str], ...] = ()) -> str:
    """*text* on one line, centered on the first match and cut to `SNIPPET_CHARS`."""
    folded = " ".join(text.split())
    if len(folded) <= SNIPPET_CHARS:
        return folded
    span = _first_match_span(folded.lower(), patterns)
    if span is None:
        return f"{folded[: SNIPPET_CHARS - 1]}…"
    start, end = span
    mid = (start + end) // 2
    window_start = max(0, min(mid - SNIPPET_CHARS // 2, start))
    if window_start == 0:
        return f"{folded[: SNIPPET_CHARS - 1]}…"
    if len(folded) - window_start <= SNIPPET_CHARS - 1:
        tail_start = len(folded) - (SNIPPET_CHARS - 1)
        return f"…{folded[tail_start:]}"
    inner = SNIPPET_CHARS - 2
    window_start = max(1, min(mid - inner // 2, start, len(folded) - inner - 1))
    return f"…{folded[window_start : window_start + inner]}…"


def _first_match_span(
    lower_text: str, patterns: tuple[re.Pattern[str], ...]
) -> tuple[int, int] | None:
    earliest: tuple[int, int] | None = None
    for pattern in patterns:
        match = pattern.search(lower_text)
        if match is None:
            continue
        if earliest is None or match.start() < earliest[0]:
            earliest = (match.start(), match.end())
    return earliest


def _parse_timestamp(stamp: str) -> datetime:
    """Parse an ISO timestamp to UTC, falling back to `_MIN_UTC` when unreadable."""
    if not stamp:
        return _MIN_UTC
    normalized = f"{stamp[:-1]}+00:00" if stamp.endswith(("Z", "z")) else stamp
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return _MIN_UTC
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _newest_first(exchange: Exchange) -> tuple[datetime, str, int]:
    """Newest stamp first in UTC; a tie by path then position, never by directory order."""
    return (_parse_timestamp(exchange.timestamp), exchange.path, exchange.index)


def _truncated_lines(result: SearchResult) -> list[str]:
    """The line saying more matched than were returned, or nothing when none did."""
    if not result.is_truncated:
        return []
    return [
        f"More matched than fit: raise limit (maximum {MAX_LIMIT}) or narrow the query."
    ]


def _skipped_lines(result: SearchResult) -> list[str]:
    """The line naming the transcript files that would not parse, or nothing."""
    if not result.skipped:
        return []
    return [
        f"Skipped {len(result.skipped)} transcript(s) that would not parse: "
        + ", ".join(result.skipped)
    ]


@lru_cache(maxsize=2048)
def _word_pattern(word: str) -> re.Pattern[str]:
    """*word* as a pattern that matches it whole, for reuse across one search.

    A substring test would read `api` out of `capital` and match a transcript that
    never mentioned the subject. Compiled once and searched across every part of
    every conversation: a history of a thousand exchanges is a regex built once
    per word, not once per part.
    """
    return re.compile(rf"(?<![^\W_]){re.escape(word)}(?![^\W_])")
