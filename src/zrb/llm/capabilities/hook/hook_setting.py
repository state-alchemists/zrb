"""The settings a deployment gives one built-in agent hook by name.

A hook registered as `memory-reviewer` is reached through
`LLM_HOOK_MEMORY_REVIEWER_<PART>`. Every reader goes through `CFG` attributes
rather than `os.environ`, so `zrb config explain` covers the keys and the
config-docs ratchet fails when one is documented nowhere.

A deployment's setting wins over the value the hook ships with: a built-in's
`config.model` is computed from other settings, not chosen, and the deployment
is the one paying the tokens. A hook file's own hook has no declared key.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.config.config import CFG

if TYPE_CHECKING:
    from pydantic_ai.models import Model


def read_hook_setting(name: str | None, part: str) -> object:
    """The declared `LLM_HOOK_<NAME>_<part>` value, or None when unset.

    A name no key was declared for reads as unset too, which is what a hook
    file's hook, or a built-in that builds no agent, gets.
    """
    if not name:
        return None
    suffix = name.upper().replace("-", "_")
    return getattr(CFG, f"LLM_HOOK_{suffix}_{part}", None)


def resolve_hook_model(
    name: str | None, configured: "str | Model | None"
) -> "str | Model | None":
    """The hook's own key, else *configured*; None leaves the caller's fallback."""
    named = read_hook_setting(name, "MODEL")
    if isinstance(named, str) and named:
        return named
    return configured


def resolve_hook_thinking(
    name: str | None, configured: "bool | str | None"
) -> "bool | str | None":
    """The hook's own key, else *configured*; None leaves `LLM_THINKING` in force.

    `False` is a value here, not an absence: thinking off is the setting that
    changes a hook's behaviour most.
    """
    named = read_hook_setting(name, "THINKING")
    if isinstance(named, (bool, str)):
        return named
    return configured
