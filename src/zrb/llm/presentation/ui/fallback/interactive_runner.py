"""The interactive session runner L0 is given, loading the full UI only when asked.

`LLMChatTask` asks `contracts/shared/session_presentation.py` for the runner that
presents an interactive session, because the task may not import the UI layer.
This module fills that seam, and `task/chat/running.py` imports it, so every chat
task has a runner however it was declared or imported: `zrb llm chat`, a task in a
`zrb_init.py`, or a chat task used as a library. It registers as the default, so a
runner the application registered first is kept.

What is registered is a stand-in. The session loop itself, `ui/session.py`, brings
the terminal UI and everything it assembles, so it is imported when a session
starts and a chat task that only ever runs one-shot never pays for it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Unpack

from zrb.llm.contracts.shared.session_presentation import (
    register_default_interactive_runner,
)

if TYPE_CHECKING:
    from zrb.llm.orchestration.task.chat.running import InteractiveSessionRunArgs
    from zrb.llm.orchestration.task.chat.task import LLMChatTask


async def run_interactive_session_on_demand(
    llm_chat_task: LLMChatTask, **session_args: Unpack[InteractiveSessionRunArgs]
) -> object:
    """Run *llm_chat_task*'s session through the UI, loading the UI now."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.presentation.ui.session import run_interactive_session

    return await run_interactive_session(llm_chat_task, **session_args)


register_default_interactive_runner(run_interactive_session_on_demand)
