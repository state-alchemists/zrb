"""`zrb memory migrate`: losslessly migrate `memory-v1` (or legacy notes) into `memory-v2`.

Read-only with respect to the source directory: `memory-v1/` and legacy notes
stay untouched beside `memory-v2/` so rollback is instant.
"""

import os

from zrb.builtin.group import memory_group
from zrb.config.config import CFG
from zrb.context.any_context import AnyContext
from zrb.input.bool_input import BoolInput
from zrb.input.str_input import StrInput
from zrb.task.make_task import make_task
from zrb.util.string.conversion import to_boolean


def _parse_scope_map(raw: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for pair in raw.split(","):
        if "=" not in pair:
            continue
        key, value = pair.split("=", 1)
        if key.strip() and value.strip():
            mapping[key.strip()] = value.strip()
    return mapping


@make_task(
    name="migrate",
    description=(
        "🧠 Migrate memory-v1 (or legacy notes) into memory-v2 without modifying "
        "the source"
    ),
    input=[
        BoolInput(
            name="dry_run",
            description="Count what would be written, and write nothing",
            prompt="Dry run?",
            default=False,
        ),
        StrInput(
            name="scope_map",
            description=(
                "Optional comma-separated tag=scope mappings for v1 -> v2 "
                "(e.g. zrb=zrb,umg=bsim/umg)"
            ),
            prompt="Scope map (tag=scope,...)",
            default="",
        ),
    ],
    group=memory_group,
)
def migrate_notes(ctx: AnyContext) -> str:
    # lazy: the memory package loads pydantic_ai-dependent modules in the tools,
    # and this command must stay cheap to register.
    from zrb.llm.contracts.memory import paths
    from zrb.llm.contracts.memory.migrate import migrate
    from zrb.llm.contracts.memory.migrate_v2 import migrate_v1_to_v2

    dry_run = to_boolean(str(ctx.input.dry_run))
    scope_map = _parse_scope_map(str(getattr(ctx.input, "scope_map", "") or ""))
    v1_dir = paths.v1_memory_dir()
    if os.path.isdir(v1_dir) and os.path.abspath(paths.memory_dir()) != os.path.abspath(
        v1_dir
    ):
        report = migrate_v1_to_v2(v1_dir, dry_run=dry_run, scope_map=scope_map or None)
        verb = "would write" if dry_run else "wrote"
        warn_block = (
            "\nWarnings:\n" + "\n".join(f"- {w}" for w in report.warnings)
            if report.warnings
            else ""
        )
        return (
            f"Memory v2 store: {paths.memory_dir()}\n"
            f"{verb} {report.facts_migrated} facts, {report.loops_migrated} loops, "
            f"{report.retired_migrated} retired, {report.days_migrated} days, "
            f"{report.weeks_migrated} weeks and {report.logs_archived} archived logs "
            f"from {v1_dir}{warn_block}\n"
            "memory-v1 was not modified."
        )

    counts = migrate(CFG.LLM_NOTES_DIR, dry_run)
    verb = "would write" if dry_run else "wrote"
    unpinned = counts.get("unpinned", 0)
    converted = counts.get("converted", 0)
    notes = ""
    if unpinned:
        notes += (
            f"\nUnpinned {unpinned} claim(s) that did not fit the core: they stay "
            "searchable and out of every first turn."
        )
    if converted:
        notes += (
            f"\nTurned {converted} open loop(s) into facts so the core fits: their "
            "claims are unchanged and still searchable."
        )
    return (
        f"Memory store: {paths.memory_dir()}\n"
        f"{verb} {counts['facts']} facts, {counts['retired']} retired, "
        f"{counts['diary']} diary entries and {counts['log_lines']} log lines "
        f"from {CFG.LLM_NOTES_DIR}{notes}\n"
        "The notes were not modified: they stay beside the store as the record "
        "it was read from."
    )
