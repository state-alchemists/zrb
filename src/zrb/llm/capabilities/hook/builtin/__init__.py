"""The hooks zrb ships: memory (reviewer, log lines, recall, the week) and the
finish-nudge judge.

The memory hooks write what a turn taught, record that it happened, put a stored
claim in front of a prompt that names its subject, and close a finished week in
one sentence. The reviewer, the week note and the finish-nudge judge are a fresh
small model reading the turn rather than machinery inside it; the log and recall
hooks call no model at all.
"""

from zrb.llm.capabilities.hook.builtin.finish_nudge import (
    create_finish_nudge_hook,
    register_finish_nudge_hook,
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

__all__ = [
    "create_memory_reviewer_hook_config",
    "register_memory_reviewer_hook",
    "create_recall_hook_config",
    "create_recall_hook",
    "register_recall_hook",
    "create_week_note_hook_config",
    "create_week_note_hook",
    "register_week_note_hook",
    "create_finish_nudge_hook",
    "register_finish_nudge_hook",
]
