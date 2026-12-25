"""Index of every `ContextVar` in zrb.

Re-exports wrappers (and the underlying `ContextVar`s) from the modules that
own them:

* `zrb.context.any_context`       - the per-task execution Context (`current_ctx`)
* `zrb.llm.contracts.shared.agent_state`    - agent-run ambient state (UI, YOLO, approval, ...)
* `zrb.llm.capabilities.permission.state`      - permission policy + agent mode (plan/default)
* `zrb.llm.capabilities.sandbox.state`         - sandbox policy (filesystem containment)
* `zrb.llm.contracts.shared.ambient_state`  - tool-scoped ambient state (worktree, session)
* `zrb.llm.contracts.shared.shell_cut`      - the run's send-now signal for an in-flight shell

Nothing here owns state. When you add, remove, or rename a `ContextVar`, also
update the per-layer tables in docs/technical-specs/context-propagation.md.

Every public `ContextVar` is re-exported here. A private one (`_`-prefixed,
read and written only by its own module) is not, and is named with its reason
in `test/architecture/test_contextvar_registry_complete.py`.
"""

from __future__ import annotations

# --- Task execution context ---
from zrb.context.any_context import current_ctx, get_current_ctx, zrb_print

# --- Permission state (policy + agent mode) ---
from zrb.llm.capabilities.permission.state import (
    current_agent_mode,
    current_permission_policy,
    get_current_agent_mode,
    get_current_permission_policy,
    permission_policy,
    set_current_agent_mode,
)

# --- Sandbox state (filesystem containment policy) ---
from zrb.llm.capabilities.sandbox.state import (
    current_sandbox_policy,
    get_current_sandbox_policy,
    sandbox_policy,
)

# --- Agent runtime state ---
from zrb.llm.contracts.shared.agent_state import (
    current_agent_run_scope,
    current_answer_presenter,
    current_approval_channel,
    current_hook_manager,
    current_hook_state_observer,
    current_llm_limiter,
    current_model,
    current_multimodal_model,
    current_nested_run,
    current_run_scope,
    current_small_model,
    current_tool_confirmation,
    current_turn_id,
    current_ui,
    current_yolo,
    get_current_agent_run_scope,
    get_current_approval_channel,
    get_current_hook_manager,
    get_current_llm_limiter,
    get_current_model,
    get_current_multimodal_model,
    get_current_run_scope,
    get_current_small_model,
    get_current_tool_confirmation,
    get_current_turn_id,
    get_current_ui,
    get_current_yolo,
    is_current_run_nested,
    pending_turn_id,
)

# --- Tool ambient state ---
from zrb.llm.contracts.shared.ambient_state import (
    active_worktree,
    current_chat_session_id,
    current_reply_emotion,
    current_speech_voice,
    get_active_worktree,
    get_current_chat_session_id,
    get_current_context_session,
    get_current_reply_emotion,
    get_current_speech_voice,
    get_current_tool_session,
    get_input_provenance,
    get_interactive_mode,
    get_session_ownership_key,
    input_provenance,
    interactive_mode,
    set_active_worktree,
    set_current_session,
    set_current_tool_session,
    set_input_provenance,
    set_interactive_mode,
)

# --- Shell send-now signal ---
from zrb.llm.contracts.shared.shell_cut import (
    current_shell_cut_signal,
    get_run_shell_cut_signal,
)

__all__ = [
    # Task execution context
    "current_ctx",
    "get_current_ctx",
    "zrb_print",
    # Agent runtime state
    "current_ui",
    "current_tool_confirmation",
    "current_yolo",
    "current_approval_channel",
    "current_hook_manager",
    "current_llm_limiter",
    "current_agent_run_scope",
    "current_nested_run",
    "is_current_run_nested",
    "current_run_scope",
    "get_current_run_scope",
    "current_turn_id",
    "get_current_turn_id",
    "pending_turn_id",
    "current_hook_state_observer",
    "current_answer_presenter",
    "current_small_model",
    "current_model",
    "current_multimodal_model",
    "get_current_ui",
    "get_current_tool_confirmation",
    "get_current_yolo",
    "get_current_approval_channel",
    "get_current_hook_manager",
    "get_current_llm_limiter",
    "get_current_agent_run_scope",
    "get_current_small_model",
    "get_current_model",
    "get_current_multimodal_model",
    # Shell send-now signal
    "current_shell_cut_signal",
    "get_run_shell_cut_signal",
    # Permission state
    "current_permission_policy",
    "current_agent_mode",
    "get_current_permission_policy",
    "permission_policy",
    "get_current_agent_mode",
    "set_current_agent_mode",
    # Sandbox state
    "current_sandbox_policy",
    "get_current_sandbox_policy",
    "sandbox_policy",
    # Tool ambient state
    "active_worktree",
    "get_active_worktree",
    "set_active_worktree",
    "get_current_tool_session",
    "set_current_tool_session",
    "get_current_context_session",
    "set_current_session",
    "input_provenance",
    "get_input_provenance",
    "set_input_provenance",
    "interactive_mode",
    "get_interactive_mode",
    "set_interactive_mode",
    "current_chat_session_id",
    "get_current_chat_session_id",
    "get_session_ownership_key",
    "current_speech_voice",
    "get_current_speech_voice",
    "current_reply_emotion",
    "get_current_reply_emotion",
]
