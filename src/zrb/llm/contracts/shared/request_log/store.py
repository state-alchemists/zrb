"""JSONL persistence and round/standalone recording for per-request telemetry."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from typing import TYPE_CHECKING, cast

from zrb.config.config import CFG
from zrb.llm.contracts.shared.request_log.fingerprint import (
    DIGEST_CHARS,
    fingerprint_message,
)
from zrb.llm.contracts.shared.request_log.model import (
    REASON_FOLLOW_UP,
    RequestRecord,
    counts_of_request,
)
from zrb.llm.contracts.shared.usage_log import (
    current_component,
    current_conversation_name,
    is_within_window,
    parse_line,
    read_month_file,
    store_files,
    store_path,
)

if TYPE_CHECKING:
    from zrb.llm.engine.agent.run.turn_cursor import TurnCursor
    from zrb.llm.engine.agent.run.typing_aliases import History

_FILE_PREFIX = "request-"


def requests_store_path(when: datetime, directory: str | None = None) -> str:
    """Return the month file path a request row at *when* belongs to."""
    return store_path(_FILE_PREFIX, when, directory)


def record_round_requests(
    cursor: "TurnCursor", new_messages: "History", reason: str
) -> None:
    """Write a row for every request sent by the round that just finished."""
    if not isinstance(new_messages, list):
        _warn_unfiled("the run could not say which messages it sent")
        return
    changes, cursor.prefix_changes = cursor.prefix_changes, []
    rows = _create_rows(
        history=cursor.history,
        new_messages=new_messages,
        turn=cursor.turn_id,
        first_index=cursor.requests,
        reason=reason,
        prefix_changes=changes,
    )
    cursor.requests += len(rows)
    if not rows:
        _warn_unfiled("the round's messages held no response to file")
        return
    record_requests(rows)


def record_standalone_requests(
    result: object,
    reason: str,
    *,
    component: str,
    hook: str = "",
    history: "History | None" = None,
) -> list[RequestRecord]:
    """Write a row for every request sent by a run outside the turn loop."""
    messages = _get_result_messages(result)
    if not messages:
        return []
    return record_requests(
        _create_rows(
            history=history if history is not None else [],
            new_messages=messages,
            turn=uuid.uuid4().hex,
            first_index=0,
            reason=reason,
            component=component,
            hook=hook,
            later_reason=reason,
        )
    )


def record_requests(records: Iterable[RequestRecord]) -> list[RequestRecord]:
    """Append every row to its month file and return the written rows."""
    written: list[RequestRecord] = []
    for path, rows in _group_by_month_file(records):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                for row in rows:
                    handle.write(json.dumps(row.to_dict(), ensure_ascii=False) + "\n")
        except OSError:
            CFG.LOGGER.warning(
                f"Request log not written: {path}. The rows for these requests are "
                f"lost, and the turn is unaffected. Check that the directory "
                f"(`{CFG.ENV_PREFIX}_LLM_USAGE_DIR`) exists and that its disk has room.",
                exc_info=True,
            )
            continue
        written.extend(rows)
    return written


def read_requests(
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    session_key: str | None = None,
    directory: str | None = None,
) -> list[RequestRecord]:
    """Return every request row in the time window, oldest first."""
    rows: list[RequestRecord] = []
    for path in store_files(_FILE_PREFIX, since, until, directory):
        rows.extend(
            read_month_file(
                path,
                _parse_request_line,
                lambda row: is_within_window(row.timestamp, since, until)
                and (session_key is None or row.session_key == session_key),
            )
        )
    rows.sort(key=lambda row: row.timestamp)
    return rows


def _warn_unfiled(why: str) -> None:
    CFG.LOGGER.warning(
        f"Request log: no rows written for this round ({why}). The turn is "
        f"unaffected, but a per-request report cannot explain it. The file is "
        f"`request-YYYY-MM.jsonl` under {CFG.LLM_USAGE_DIR} "
        f"(`{CFG.ENV_PREFIX}_LLM_USAGE_DIR`)."
    )


def _get_result_messages(result: object) -> "History":
    new_messages = getattr(result, "new_messages", None)
    if not callable(new_messages):
        return []
    produced = new_messages()
    return produced if isinstance(produced, list) else []


def _create_rows(
    *,
    history: "History",
    new_messages: "History",
    turn: str,
    first_index: int,
    reason: str,
    component: str | None = None,
    hook: str = "",
    later_reason: str = REASON_FOLLOW_UP,
    prefix_changes: "list[dict[str, object] | None] | None" = None,
) -> list[RequestRecord]:
    session = current_conversation_name()
    row_component = current_component() if component is None else component
    sent = list(_iter_requests_sent(history, new_messages))
    # One comparison per request the run sent, in order. A count that does not
    # match the responses cannot be paired safely, so no row claims one.
    changes = (
        prefix_changes
        if prefix_changes and len(prefix_changes) == len(sent)
        else [None] * len(sent)
    )
    rows: list[RequestRecord] = []
    index = first_index
    for (digest, prompt_messages, response), change in zip(sent, changes):
        rows.append(
            RequestRecord(
                timestamp=_get_response_timestamp(response),
                model=_get_response_model(response),
                session=session,
                component=row_component,
                hook=hook,
                reason=reason if index == first_index else later_reason,
                turn=turn,
                index=index,
                prompt_hash=digest,
                prompt_messages=prompt_messages,
                cost=_get_response_cost(response),
                prefix_change=change,
                **counts_of_request(getattr(response, "usage", None)),
            )
        )
        index += 1
    return rows


def _iter_requests_sent(
    base: "History", new_messages: "History"
) -> Iterator[tuple[str, int, object]]:
    hasher = hashlib.sha256()

    def fold(messages: "History", count: int) -> int:
        for message in messages:
            hasher.update(fingerprint_message(message))
            count += 1
        return count

    count = fold(base, 0)
    for message in new_messages:
        if getattr(message, "kind", None) == "response":
            yield hasher.hexdigest()[:DIGEST_CHARS], count, message
        count = fold([message], count)


def _group_by_month_file(
    records: Iterable[RequestRecord],
) -> Iterator[tuple[str, list[RequestRecord]]]:
    grouped: dict[str, list[RequestRecord]] = {}
    for record in records:
        grouped.setdefault(requests_store_path(record.timestamp), []).append(record)
    yield from grouped.items()


def _parse_request_line(line: str) -> RequestRecord | None:
    return parse_line(line, RequestRecord.from_dict, "request line")


def _get_response_timestamp(response: object) -> datetime:
    value = getattr(response, "timestamp", None)
    return value if isinstance(value, datetime) else datetime.now(timezone.utc)


def _get_response_model(response: object) -> str:
    value = getattr(response, "model_name", None)
    return value if isinstance(value, str) else ""


def _get_response_cost(response: object) -> float | None:
    value = getattr(getattr(response, "usage", None), "cost", None)
    if value is None:
        return None
    try:
        return float(cast(float, value))
    except (TypeError, ValueError):
        return None
