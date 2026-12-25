"""Customize the built-in chat task without paying for it at startup.

`zrb llm chat` is registered as a `LazyTask` stand-in so that no command pays
for pydantic-ai (ADR-0031). `on_chat` is the plugin-facing name for the one
call that keeps that deferral: hand over the work, not the task.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from zrb.task.any_task import AnyTask

if TYPE_CHECKING:
    from zrb.llm.orchestration.task.chat.task import LLMChatTask


def on_chat(configure: Callable[["LLMChatTask"], None]) -> None:
    """Run *configure* on the chat task: when it loads, or now if it already has.

    Use it from a plugin's `zrb_init.py` to add a tool, a hook factory or a
    policy: `on_chat(lambda task: task.append_tool(my_tool))`. The callback runs
    once, in registration order, before the first caller sees the task, so a
    plugin never imports the chat task (and pydantic-ai) while `zrb --help`
    loads its init script. A task that is already resolved is configured
    immediately, so a plugin loaded late behaves the same.

    Args:
        configure: Called with the real `LLMChatTask`.
    """
    # lazy: transitively heavy — `zrb.builtin` registers every built-in task on
    # `cli`; a plugin that only wants the version check must not pay for it.
    from zrb.builtin.llm.deferred import llm_chat

    llm_chat.on_resolve(cast(Callable[[AnyTask], None], configure))
