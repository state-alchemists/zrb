"""The approval contract, re-exported for engine and UI code."""

from __future__ import annotations

from zrb.llm.capabilities.approval.any_approval_channel import (
    AnyApprovalChannel,
    ApprovalContext,
    ApprovalResult,
)

__all__ = [
    "AnyApprovalChannel",
    "ApprovalContext",
    "ApprovalResult",
]
