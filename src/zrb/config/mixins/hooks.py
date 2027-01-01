"""Hook config: enable toggle, hook dirs, timeout, the LLM name twin, and the
transcript cuts an agent hook reads through."""

from __future__ import annotations

from zrb.config.env_field import (
    EnvField,
    comma_join,
    comma_list,
    on_off,
    path_list,
    path_list_join,
)
from zrb.config.mixins.llm.core import parse_thinking_level
from zrb.util.string.conversion import to_boolean

# The per-hook cuts repeat one sentence each. Written once, so six keys cannot
# drift into saying different things about one cut; `zrb config explain` fills
# the prefix in for whichever key was asked about.
_PER_HOOK_RETURN_DOC = (
    "Characters of a tool return this hook keeps at the top of its transcript, "
    "for this hook alone, overriding {ENV_PREFIX}_LLM_HOOK_TOOL_RETURN_HEAD_CHARS. "
    "Unset inherits that. The tail cut and the memory tools' whole returns are "
    "not settable: they are the shape of the cut, not a budget."
)
_PER_HOOK_ARGS_DOC = (
    "Characters one tool call's arguments are cut to in this hook's transcript, "
    "for this hook alone, overriding {ENV_PREFIX}_LLM_HOOK_TOOL_CALL_ARGS_CHARS. "
    "Unset inherits that. Zero keeps every argument whole."
)

# The per-hook model and thinking keys, one pair per built-in hook that builds an
# agent, repeat their sentence the same way. `zrb config explain` fills the
# prefix in for whichever key was asked about.
_PER_HOOK_MODEL_DOC = (
    "Model this hook runs on, for this hook alone. Unset keeps the model the "
    "hook ships with (usually {ENV_PREFIX}_LLM_SMALL_MODEL, else the run's "
    "own). A deployment's setting wins over the hook's built-in choice."
)
_PER_HOOK_THINKING_DOC = (
    "Thinking level this hook runs with, for this hook alone, parsed like "
    "{ENV_PREFIX}_LLM_THINKING: 'minimal'/'low'/'medium'/'high'/'xhigh'/'max' or "
    "'true'/'false'. Unset inherits {ENV_PREFIX}_LLM_THINKING. Only on/off is "
    "honoured by every model; effort levels need one whose API reads them."
)

# The timeout keys share one consequence, so the sentence is written once.
_PER_HOOK_TIMEOUT_DOC = (
    "Seconds this hook may run before it is cancelled, for this hook alone. "
    "A run wraps up before it: lookups are withdrawn at 60% of this and every "
    "tool at 80%. Raise it when moving the hook to a slower model: a run that "
    "is cancelled keeps only what it had already written. A larger value also makes quitting `zrb llm chat` wait "
    "longer while the hook is still running, because shutdown waits an agent "
    "hook's own timeout before cancelling it. A positive whole number. "
)


def parse_positive_int(raw: str) -> int:
    value = int(raw)
    if value <= 0:
        raise ValueError(f"expected a positive whole number, got {value}")
    return value


class HooksMixin:
    ENV_PREFIX: str

    def __init__(self):
        self.DEFAULT_HOOKS_ENABLED: str = "on"
        self.DEFAULT_HOOKS_DIRS: str = ""
        self.DEFAULT_HOOKS_TIMEOUT: str = "30000"
        self.DEFAULT_HOOKS_EXIT_TIMEOUT: str = "2000"
        self.DEFAULT_LLM_HOOKS: str = ""
        self.DEFAULT_LLM_HOOK_TOOL_RETURN_HEAD_CHARS: str = "600"
        self.DEFAULT_LLM_HOOK_TOOL_CALL_ARGS_CHARS: str = "2000"
        self.DEFAULT_LLM_HOOK_MEMORY_REVIEWER_TIMEOUT: str = "90"
        self.DEFAULT_LLM_HOOK_MEMORY_WEEK_TIMEOUT: str = "60"
        self.DEFAULT_LLM_HOOK_MEMORY_YEAR_TIMEOUT: str = "90"
        super().__init__()

    HOOKS_ENABLED = EnvField(
        to_boolean, serialize=on_off, doc="Enable/disable the hooks subsystem entirely."
    )

    HOOKS_DIRS = EnvField(
        path_list,
        serialize=path_list_join,
        doc="Colon-separated (semicolon on Windows) directories to scan for hook scripts.",
    )

    HOOKS_TIMEOUT = EnvField(int, doc="Timeout in milliseconds for hook execution.")

    HOOKS_EXIT_TIMEOUT = EnvField(
        int,
        doc=(
            "Milliseconds the chat TUI waits, as it exits, for hooks still "
            "running — a Stop hook Ctrl+C fired, then SessionEnd and detached "
            "hooks sharing one budget — before cancelling them. An agent "
            "hook gets no more, and a cancelled hook's grace to stop (up to "
            "0.5 s) comes out of it: a memory review cut here stays queued."
        ),
    )

    LLM_HOOKS = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Name allowlist for the hooks the CLI dispatches, the env twin of "
            "`hook_registry`. Empty means all registered hooks. "
            "Non-empty restricts dispatch to the named hooks. Finer edits live "
            "in zrb_init.py via `hook_registry` mutation."
        ),
    )

    LLM_HOOK_TOOL_RETURN_HEAD_CHARS = EnvField(
        int,
        doc=(
            "Characters of a tool return an agent hook keeps at the top of its "
            "transcript, with the number dropped named where the rest went. The "
            "fallback for every hook that names neither its own key nor a "
            "`render_policy`. A return is also cut at the bottom, 600 characters "
            "of it, and that tail is not settable: both ends are kept because a "
            "head-only cut can invert what the return said, which makes the tail "
            "the shape of the cut rather than a budget. The width is affordable "
            "because an agent hook can re-derive the file a return came from with "
            "`Read`, which reads it as it stands after the turn. There is no whole "
            "transcript here; a hook that wants returns untouched sets its own "
            '`render_policy` to `{"tool_return_head_chars": null}`. '
            "Default: 600."
        ),
    )

    LLM_HOOK_TOOL_CALL_ARGS_CHARS = EnvField(
        int,
        doc=(
            "Characters one tool call's arguments are cut to in an agent hook's "
            "transcript, both ends kept, with the gap named. The fallback for "
            "every hook that names neither its own key nor a `render_policy`. "
            "Returns carry most of a transcript's characters, but a `Write` or a "
            "board write carries the whole deliverable in its arguments, so a "
            "reader handed capped returns and whole arguments still pays for the "
            "largest thing the turn produced. 0 keeps every argument whole. "
            "Default: 2000."
        ),
    )

    LLM_HOOK_MEMORY_REVIEWER_TOOL_RETURN_HEAD_CHARS = EnvField(
        int, nullable=True, doc=_PER_HOOK_RETURN_DOC
    )

    LLM_HOOK_MEMORY_REVIEWER_TOOL_CALL_ARGS_CHARS = EnvField(
        int, nullable=True, doc=_PER_HOOK_ARGS_DOC
    )

    LLM_HOOK_MEMORY_REVIEWER_MODEL = EnvField(
        str, nullable=True, doc=_PER_HOOK_MODEL_DOC
    )

    LLM_HOOK_MEMORY_REVIEWER_THINKING = EnvField(
        parse_thinking_level, nullable=True, doc=_PER_HOOK_THINKING_DOC
    )

    LLM_HOOK_MEMORY_REVIEWER_TIMEOUT = EnvField(
        parse_positive_int, doc=_PER_HOOK_TIMEOUT_DOC + "Default: 90."
    )

    LLM_HOOK_MEMORY_WEEK_MODEL = EnvField(str, nullable=True, doc=_PER_HOOK_MODEL_DOC)

    LLM_HOOK_MEMORY_WEEK_THINKING = EnvField(
        parse_thinking_level, nullable=True, doc=_PER_HOOK_THINKING_DOC
    )

    LLM_HOOK_MEMORY_WEEK_TIMEOUT = EnvField(
        parse_positive_int, doc=_PER_HOOK_TIMEOUT_DOC + "Default: 60."
    )
    LLM_HOOK_MEMORY_YEAR_TIMEOUT = EnvField(
        parse_positive_int, doc=_PER_HOOK_TIMEOUT_DOC + "Default: 90."
    )
