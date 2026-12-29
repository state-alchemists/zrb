"""The hooks zrb ships: memory (reviewer, log lines, recall, the week) and the
finish-nudge judge.

The memory hooks write what a turn taught, record that it happened, put a stored
claim in front of a prompt that names its subject, and close a finished week in
one sentence. The reviewer, the week note and the finish-nudge judge are a fresh
small model reading the turn rather than machinery inside it; the log and recall
hooks call no model at all.

`BUILTIN_HOOK_FACTORIES` is the ordered list of what every `HookManager` seeds
itself with: the factories above, plus the skill-frontmatter replay. A factory
reads `CFG` when it runs, so a toggle applies on the next load or `reload()`.
"""

from typing import TYPE_CHECKING, Callable, NamedTuple

from zrb.llm.capabilities.hook.builtin.finish_nudge import (
    create_finish_nudge_hook,
    register_finish_nudge_hook,
)
from zrb.llm.capabilities.hook.builtin.memory_cue import (
    create_cue_guard_hook,
    create_cue_guard_hook_config,
    create_cue_hook,
    create_cue_hook_config,
    register_cue_hook,
)
from zrb.llm.capabilities.hook.builtin.memory_recall import (
    create_recall_hook,
    create_recall_hook_config,
    register_recall_hook,
)
from zrb.llm.capabilities.hook.builtin.memory_reviewer import (
    create_memory_reviewer_hook_config,
    register_memory_reviewer_hook,
)
from zrb.llm.capabilities.hook.builtin.memory_week import (
    create_week_note_hook,
    create_week_note_hook_config,
    register_week_note_hook,
)
from zrb.llm.capabilities.hook.skill_frontmatter import register_skill_frontmatter_hooks

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager


class BuiltinHookFactory(NamedTuple):
    """A hook factory every manager runs on load, under a stable name."""

    name: str
    register: "Callable[[HookManager], None]"


# Order is registration order. Pinned by
# test/llm/capabilities/hook/builtin/test_builtin_hook_factories.py.
BUILTIN_HOOK_FACTORIES: tuple[BuiltinHookFactory, ...] = (
    BuiltinHookFactory("memory-reviewer", register_memory_reviewer_hook),
    BuiltinHookFactory("memory-recall", register_recall_hook),
    BuiltinHookFactory("memory-cue", register_cue_hook),
    BuiltinHookFactory("memory-week", register_week_note_hook),
    BuiltinHookFactory("finish-nudge", register_finish_nudge_hook),
    BuiltinHookFactory("skill-frontmatter", register_skill_frontmatter_hooks),
)

__all__ = [
    "BUILTIN_HOOK_FACTORIES",
    "BuiltinHookFactory",
    "create_memory_reviewer_hook_config",
    "register_memory_reviewer_hook",
    "create_recall_hook_config",
    "create_recall_hook",
    "register_recall_hook",
    "create_cue_hook_config",
    "create_cue_hook",
    "create_cue_guard_hook_config",
    "create_cue_guard_hook",
    "register_cue_hook",
    "create_week_note_hook_config",
    "create_week_note_hook",
    "register_week_note_hook",
    "create_finish_nudge_hook",
    "register_finish_nudge_hook",
]
