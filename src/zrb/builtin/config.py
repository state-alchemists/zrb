"""The config task: explain every configuration knob.

Each `EnvField` on `CFG` is listed with its value, where that value came from,
and its description, wrapped to the width of the terminal. Values are reported,
never written: the configuration belongs to the environment and `zrb_init.py`."""

import os
import shutil
import textwrap
from typing import NamedTuple

from zrb.builtin.group import config_group
from zrb.config.config import CFG
from zrb.config.env_field import EnvField
from zrb.context.any_context import AnyContext
from zrb.input.str_input import StrInput
from zrb.task.make_task import make_task
from zrb.util.cli.style import stylize_cyan, stylize_green, stylize_muted

_INDENT = "    "
_MIN_WIDTH = 60


class _ConfigEntry(NamedTuple):
    env_var: str
    value: str
    default: str
    is_set: bool
    is_secret: bool
    description: str


@make_task(
    name="explain",
    description="📖 Show configuration reference",
    input=StrInput(
        name="keyword",
        description="Filter by name or description (optional)",
        prompt="Keyword to filter (leave empty for all)",
        default="",
        always_prompt=False,
    ),
    retries=0,
    group=config_group,
    alias="explain",
)
def explain_config(ctx: AnyContext) -> None:
    entries = _get_entries(ctx.input.keyword)
    if not entries:
        ctx.print("No matching configuration entries found.")
        return
    if len(entries) == 1:
        ctx.print(_render_detail(entries[0]), plain=True)
        return
    ctx.print(_render_entries(entries), plain=True)


def _get_entries(keyword: str) -> list[_ConfigEntry]:
    """Every config field whose name or description matches *keyword*."""
    entries: list[_ConfigEntry] = []
    seen: set[str] = set()
    normalized = keyword.lower()
    for cls in type(CFG).__mro__:
        for name, field in vars(cls).items():
            if not isinstance(field, EnvField) or name in seen:
                continue
            seen.add(name)
            entry = _get_entry(name, field)
            if _should_include_entry(entry, normalized):
                entries.append(entry)
    return sorted(entries, key=lambda entry: entry.env_var)


def _get_entry(name: str, field: EnvField) -> _ConfigEntry:
    value, default = _get_display_value(name, field)
    description = (field.__doc__ or "").replace("{ENV_PREFIX}", CFG.ENV_PREFIX)
    return _ConfigEntry(
        env_var=field.env_key(CFG.ENV_PREFIX),
        value=value,
        default=default,
        is_set=_has_env_value(field),
        is_secret=field.secret,
        description=description,
    )


def _get_display_value(name: str, field: EnvField) -> tuple[str, str]:
    """A field's display value and default, or ``("(error)", "")`` if unreadable."""
    try:
        raw = getattr(CFG, name)
        if field.secret:
            return ("[set]" if raw not in (None, "") else "[unset]"), ""
        value = "" if raw is None else field.serialize(raw)
        return value, field.get_default(CFG)
    except (ValueError, TypeError):
        return "(error)", ""


def _has_env_value(field: EnvField) -> bool:
    """Whether a non-empty env var chose this setting; empty reads as default."""
    return any(os.environ.get(key) for key in field.get_read_keys(CFG.ENV_PREFIX))


def _should_include_entry(entry: _ConfigEntry, keyword: str) -> bool:
    return (
        not keyword
        or keyword in entry.env_var.lower()
        or keyword in entry.description.lower()
    )


def _render_entries(entries: list[_ConfigEntry]) -> str:
    """Render entries as a definition list, one knob per block::

        ENV_PREFIX_LLM_MODEL = openai:gpt-5.6-luna (set)
            Primary LLM model identifier.

    `(set)` marks a value chosen in the environment or `zrb_init.py`;
    `(default)` one zrb fell back to.

    Names run to 52 characters, too wide for columns. Each description line
    wraps independently, preserving bulleted lists.
    """
    width = _get_terminal_width()
    blocks: list[str] = []
    truncated = False
    for entry in entries:
        block, was_truncated = _render_entry(entry, width)
        blocks.append(block)
        truncated = truncated or was_truncated
    rendered = "\n\n".join(blocks)
    if truncated:
        rendered += "\n\n" + stylize_muted(
            f"Some values are shortened. Run `{CFG.ROOT_GROUP_NAME} config explain <NAME>` "
            "for one knob to see its full value."
        )
    return rendered


def _render_entry(entry: _ConfigEntry, width: int) -> tuple[str, bool]:
    source = _get_source_label(entry)
    value, was_truncated = _get_one_line_value(
        entry.value, width - len(entry.env_var) - len(source) - 4
    )
    header = stylize_cyan(entry.env_var)
    if value:
        header = f"{header} = {stylize_green(value)}"
    header = f"{header} {stylize_muted(source)}"
    lines = [header, *_wrap_description(entry.description, width)]
    return "\n".join(lines), was_truncated


def _render_detail(entry: _ConfigEntry) -> str:
    """Full, untruncated view of a single knob.

    Shown when a filter narrows to one entry; value lines are verbatim, so a
    multi-line value such as ``ENV_PREFIX_BANNER`` keeps its shape.
    """
    lines = [stylize_cyan(entry.env_var), ""]
    lines.append(stylize_muted(f"Value {_get_source_label(entry)}:"))
    lines.extend(_get_verbatim_lines(entry.value))
    if entry.is_set and not entry.is_secret:
        lines.extend(["", stylize_muted("Default:")])
        lines.extend(_get_verbatim_lines(entry.default))
    if entry.description.strip():
        lines.extend(["", stylize_muted("Description:")])
        lines.extend(_wrap_description(entry.description, _get_terminal_width()))
    return "\n".join(lines)


def _get_terminal_width() -> int:
    """Usable width, floored so a narrow or unknown terminal still reads."""
    return max(shutil.get_terminal_size(fallback=(100, 24)).columns, _MIN_WIDTH)


def _get_source_label(entry: _ConfigEntry) -> str:
    return "(set)" if entry.is_set else "(default)"


def _get_one_line_value(value: str, budget: int) -> tuple[str, bool]:
    """Collapse *value* to a single line within *budget*, flagging truncation."""
    flat = " ".join(value.split())
    budget = max(budget, 20)
    if len(flat) <= budget:
        return flat, len(flat) != len(value.strip())
    return flat[: budget - 1] + "…", True


def _wrap_description(description: str, width: int) -> list[str]:
    """Wrap each source line separately so bulleted options stay bulleted."""
    out: list[str] = []
    for raw_line in description.splitlines():
        if not raw_line.strip():
            out.append("")
            continue
        out.extend(
            textwrap.wrap(
                raw_line,
                width=width,
                initial_indent=_INDENT,
                subsequent_indent=_INDENT,
            )
            or [_INDENT + raw_line.strip()]
        )
    return out


def _get_verbatim_lines(value: str) -> list[str]:
    if value == "":
        return [f"{_INDENT}{stylize_muted('(empty)')}"]
    return [f"{_INDENT}{stylize_green(line)}" for line in value.splitlines()]
