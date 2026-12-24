"""The `/usage` "Who spent it" section: spend per caller, and per hook under it."""

from __future__ import annotations

from zrb.llm.contracts.shared.usage_log import UsageRecord
from zrb.llm.orchestration.custom_command.usage.aggregate import (
    INPUT_TOKENS,
    RecordGroups,
    group_records,
    order_by_input_tokens,
    sum_field,
)
from zrb.llm.orchestration.custom_command.usage.format import (
    COMPONENT_WIDTH,
    ellipsize,
    format_share,
    format_token_columns,
)

_ROW_INDENT = 4
# A hook row sits two characters further in than its component, with a name
# column two narrower, so both put their run counts in one column.
_HOOK_INDENT = _ROW_INDENT + 2
_HOOK_WIDTH = COMPONENT_WIDTH - 2
# The hook of records written before `UsageRecord.hook` existed. It stays a row
# so the hook rows still add up to the component above them.
_UNNAMED_HOOK = "(unnamed)"


def render_component_section(records: list[UsageRecord]) -> list[str]:
    """Who spent the tokens, when there is more than one of anything.

    The model table is per model, because a model is what a provider bills for;
    this is per caller, because "the turn cost 120k" and "the memory reviewer
    cost 40k of it" are two questions about the same money. A window where every
    record is the conversation's own rounds gets no section.

    A caller that is several hooks at once prints those hooks under it, because
    one `hook_agent` row cannot say which hook spent the tokens. A window
    holding only that caller is drawn for the same reason.
    """
    groups = group_records(records, lambda record: record.component or "other")
    total_input = sum_field(records, INPUT_TOKENS)
    rows: list[str] = []
    has_hook_rows = False
    for component, runs in order_by_input_tokens(groups):
        rows.append(
            _render_breakdown_row(
                _ROW_INDENT, COMPONENT_WIDTH, component, runs, total_input
            )
        )
        hook_rows = _render_hook_rows(runs, total_input)
        has_hook_rows = has_hook_rows or bool(hook_rows)
        rows.extend(hook_rows)
    if len(groups) < 2 and not has_hook_rows:
        return []
    header = (
        f"{' ' * _ROW_INDENT}{'component':<{COMPONENT_WIDTH}}{'runs':>6}{'input':>10}"
        f"{'output':>10}{'cache read':>12}{'share':>7}"
    )
    return ["  Who spent it", header, *rows]


def _render_hook_rows(runs: list[UsageRecord], total_input: int) -> list[str]:
    """The hooks behind one component, named under it.

    `hook_agent` is every AGENT-type hook at once, so its own row gives their
    combined cost and these rows say which of them spent it. A single named hook
    is drawn too; a single group that named nobody draws nothing, since
    `(unnamed)` adds no fact to the row it repeats.
    """
    groups = _group_by_hook(runs)
    if len(groups) < 2:
        hook, hook_runs = next(iter(groups.items()))
        return (
            []
            if hook == _UNNAMED_HOOK
            else [_render_hook_row(hook, hook_runs, total_input)]
        )
    return [
        _render_hook_row(hook, hook_runs, total_input)
        for hook, hook_runs in order_by_input_tokens(groups)
    ]


def _group_by_hook(runs: list[UsageRecord]) -> RecordGroups:
    return group_records(runs, lambda record: record.hook or _UNNAMED_HOOK)


def _render_hook_row(hook: str, runs: list[UsageRecord], total_input: int) -> str:
    return _render_breakdown_row(_HOOK_INDENT, _HOOK_WIDTH, hook, runs, total_input)


def _render_breakdown_row(
    indent: int, name_width: int, name: str, runs: list[UsageRecord], total_input: int
) -> str:
    share = format_share(sum_field(runs, INPUT_TOKENS), total_input)
    return (
        f"{' ' * indent}{ellipsize(name, name_width):<{name_width}}"
        f"{format_token_columns(runs)}"
        f"{share:>7}"
    )
