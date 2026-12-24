"""What a run resolved from its arguments and the parent run's ambient state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.capabilities.permission.policy import PermissionPolicy
    from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
    from zrb.llm.contracts.shared.agent_state import AnyToolConfirmation
    from zrb.llm.presentation.ui.any_ui import AnyUI


@dataclass(frozen=True)
class RunEnvironment:
    """The collaborators one run holds for its whole turn."""

    ui: AnyUI
    tool_confirmation: AnyToolConfirmation
    yolo: bool
    approval_channel: AnyApprovalChannel | None
    hook_manager: HookManager
    permission_policy: PermissionPolicy | None
    sandbox_policy: SandboxPolicy | None
    nested: bool
