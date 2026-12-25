"""The stable surface a zrb plugin imports instead of zrb's internals.

A plugin lives in its own repository and loads through the init-modules
setting. Before this package it reached into `zrb.llm.capabilities.tool_call.tool_policy`,
`zrb.llm.engine.agent` and a dozen other paths that move whenever zrb reshapes
a layer, and carried a compatibility ladder of `try`/`except ImportError` per
name. `zrb.plugin` is the one place those names are promised to stay, under the
version in `PLUGIN_API_VERSION` (see `docs/llm/plugin-api.md`).

Every name except the version trio resolves on first access (PEP 562), so
`import zrb.plugin` loads no `zrb.llm` module: a plugin that only calls
`require_plugin_api` costs a fresh interpreter nothing. `zrb.plugin.ui` and
`zrb.plugin.media` hold the UI and voice/camera names the same way. Nothing
under `src/zrb` imports this package; it is outbound-only.
"""

from typing import TYPE_CHECKING

from zrb.plugin.lazy_exports import resolve_export
from zrb.plugin.version import PLUGIN_API_VERSION, PluginApiError, require_plugin_api

# The names below are resolved at runtime by `__getattr__`; these imports are
# for readers, IDEs and pyright only.
if TYPE_CHECKING:
    from zrb.config.config import CFG
    from zrb.context.any_context import AnyContext
    from zrb.llm.capabilities.hook import (
        AgentHookConfig,
        HookConfig,
        HookContext,
        HookEvent,
        HookResult,
        HookType,
    )
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.capabilities.permission import Capability, tag
    from zrb.llm.capabilities.skill import Skill
    from zrb.llm.capabilities.skill.registry import skill_registry
    from zrb.llm.capabilities.tool import read_file as read_file_tool
    from zrb.llm.capabilities.tool import run_shell_command as run_shell_command_tool
    from zrb.llm.capabilities.tool.multimodal_describe import create_image_tool_return
    from zrb.llm.capabilities.tool_call import auto_approve
    from zrb.llm.contracts.config.limiter import get_run_llm_limiter
    from zrb.llm.contracts.config.model_resolver import ModelResolver, model_resolver
    from zrb.llm.contracts.shared.agent_runner import create_agent, run_agent
    from zrb.llm.contracts.shared.agent_state import get_current_hook_manager
    from zrb.llm.contracts.shared.input_source import InputProvenance
    from zrb.llm.engine.agent.types import BinaryContent
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.presentation.ui.trigger import (
        TriggerInput,
        TriggerMessage,
        TriggerReply,
    )
    from zrb.plugin.chat import on_chat

__all__ = [
    "PLUGIN_API_VERSION",
    "PluginApiError",
    "require_plugin_api",
    "on_chat",
    "LLMChatTask",
    "auto_approve",
    "Capability",
    "tag",
    "read_file_tool",
    "run_shell_command_tool",
    "create_image_tool_return",
    "BinaryContent",
    "create_agent",
    "run_agent",
    "get_run_llm_limiter",
    "HookContext",
    "HookEvent",
    "HookManager",
    "HookResult",
    "HookConfig",
    "HookType",
    "AgentHookConfig",
    "get_current_hook_manager",
    "Skill",
    "skill_registry",
    "TriggerInput",
    "TriggerMessage",
    "TriggerReply",
    "InputProvenance",
    "CFG",
    "AnyContext",
    "model_resolver",
    "ModelResolver",
]

# name -> `module` or `module:attribute` that defines it, resolved on first
# access. Where zrb has the same name at the top level, this points at the same
# definition, so `zrb.plugin.X is zrb.X`.
_LAZY_EXPORTS = {
    "on_chat": "zrb.plugin.chat",
    "LLMChatTask": "zrb.llm.orchestration.task.chat.task",
    "auto_approve": "zrb.llm.capabilities.tool_call",
    "Capability": "zrb.llm.capabilities.permission",
    "tag": "zrb.llm.capabilities.permission",
    "read_file_tool": "zrb.llm.capabilities.tool:read_file",
    "run_shell_command_tool": "zrb.llm.capabilities.tool:run_shell_command",
    "create_image_tool_return": "zrb.llm.capabilities.tool.multimodal_describe",
    "BinaryContent": "zrb.llm.engine.agent.types",
    "create_agent": "zrb.llm.contracts.shared.agent_runner",
    "run_agent": "zrb.llm.contracts.shared.agent_runner",
    "get_run_llm_limiter": "zrb.llm.contracts.config.limiter",
    "HookContext": "zrb.llm.capabilities.hook",
    "HookEvent": "zrb.llm.capabilities.hook",
    "HookManager": "zrb.llm.capabilities.hook.manager",
    "HookResult": "zrb.llm.capabilities.hook",
    "HookConfig": "zrb.llm.capabilities.hook",
    "HookType": "zrb.llm.capabilities.hook",
    "AgentHookConfig": "zrb.llm.capabilities.hook",
    "get_current_hook_manager": "zrb.llm.contracts.shared.agent_state",
    "Skill": "zrb.llm.capabilities.skill",
    "skill_registry": "zrb.llm.capabilities.skill.registry",
    "TriggerInput": "zrb.llm.presentation.ui.trigger",
    "TriggerMessage": "zrb.llm.presentation.ui.trigger",
    "TriggerReply": "zrb.llm.presentation.ui.trigger",
    "InputProvenance": "zrb.llm.contracts.shared.input_source",
    "CFG": "zrb.config.config",
    "AnyContext": "zrb.context.any_context",
    "model_resolver": "zrb.llm.contracts.config.model_resolver",
    "ModelResolver": "zrb.llm.contracts.config.model_resolver",
}

# Name -> the replacement a deprecation warning names. A deprecated name stays in
# `__all__` and `_LAZY_EXPORTS` until the next major API version.
_DEPRECATED: dict[str, str] = {}


def __getattr__(name: str) -> object:
    """Resolve a plugin API export on first access (PEP 562)."""
    return resolve_export(__name__, _LAZY_EXPORTS, name, _DEPRECATED)


def __dir__() -> list[str]:
    """Keep lazily-exported names visible to `dir()` (PEP 562)."""
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
