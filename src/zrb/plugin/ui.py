"""UI and approval names for a plugin that renders choices or asks for approval.

A plugin that puts the chat's questions somewhere else (an avatar's speech bubble,
a phone) implements an approval channel or a picker, and needs `StdUI` as the
fallback it delegates to. Names resolve on first access (PEP 562), so importing
this module loads no `zrb.llm` module. See `docs/llm/plugin-api.md`.
"""

from typing import TYPE_CHECKING

from zrb.plugin.lazy_exports import resolve_export

if TYPE_CHECKING:
    from zrb.llm.capabilities.approval import (
        AnyApprovalChannel,
        ApprovalContext,
        ApprovalResult,
    )
    from zrb.llm.contracts.ui.any_ui_picker import AnyUIPicker, ChoiceSpec
    from zrb.llm.presentation.ui.any_ui import AnyUI
    from zrb.llm.presentation.ui.fallback.std_ui import StdUI

__all__ = [
    "AnyApprovalChannel",
    "ApprovalContext",
    "ApprovalResult",
    "AnyUIPicker",
    "ChoiceSpec",
    "StdUI",
    "AnyUI",
]

_LAZY_EXPORTS = {
    "AnyApprovalChannel": "zrb.llm.capabilities.approval",
    "ApprovalContext": "zrb.llm.capabilities.approval",
    "ApprovalResult": "zrb.llm.capabilities.approval",
    "AnyUIPicker": "zrb.llm.contracts.ui.any_ui_picker",
    "ChoiceSpec": "zrb.llm.contracts.ui.any_ui_picker",
    "StdUI": "zrb.llm.presentation.ui.fallback.std_ui",
    "AnyUI": "zrb.llm.presentation.ui.any_ui",
}

_DEPRECATED: dict[str, str] = {}


def __getattr__(name: str) -> object:
    """Resolve a UI export on first access (PEP 562)."""
    return resolve_export(__name__, _LAZY_EXPORTS, name, _DEPRECATED)


def __dir__() -> list[str]:
    """Keep lazily-exported names visible to `dir()` (PEP 562)."""
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
