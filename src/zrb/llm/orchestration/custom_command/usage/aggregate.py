"""Sums and groupings over usage records, shared by the `/usage` sections."""

from __future__ import annotations

from collections.abc import Callable

from zrb.llm.contracts.shared.usage_log import UsageRecord

INPUT_TOKENS = "input_tokens"
OUTPUT_TOKENS = "output_tokens"
CACHE_READ_TOKENS = "cache_read_tokens"

RecordGroups = dict[str, list[UsageRecord]]


def sum_field(records: list[UsageRecord], field: str) -> int:
    return sum(getattr(record, field) for record in records)


def group_records(
    records: list[UsageRecord], get_key: Callable[[UsageRecord], str]
) -> RecordGroups:
    groups: RecordGroups = {}
    for record in records:
        groups.setdefault(get_key(record), []).append(record)
    return groups


def group_by_model(records: list[UsageRecord]) -> RecordGroups:
    return group_records(records, lambda record: record.model or "(unknown)")


def order_by_input_tokens(groups: RecordGroups) -> list[tuple[str, list[UsageRecord]]]:
    return sorted(groups.items(), key=lambda item: -sum_field(item[1], INPUT_TOKENS))
