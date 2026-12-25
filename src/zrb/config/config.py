"""Composes the global `CFG` from category mixins.

Every setting and DEFAULT_* constant lives in a mixin under `mixins/`;
access stays flat (`CFG.LLM_MODEL`).

To find a setting:
- foundation/env/shell/init/version/banner   -> mixins/foundation.py
- web HTTP/auth/branding/pagination          -> mixins/web.py
- LLM model/API key/base URL                 -> mixins/llm/core.py
- LLM UI styles/commands/intervals          -> mixins/llm/ui.py, which
  itself stitches together (not imported here directly) ui_styles.py,
  ui_commands.py and ui_runtime.py
- Agent's own browser                        -> mixins/llm/browser.py
- Camera / dictation / speech / voice preset -> mixins/llm/camera.py,
  dictation.py, speech.py, voice.py
- Emotion read from prompts and replies      -> mixins/llm/emotion.py
- Screenshot command and tool                -> mixins/llm/screenshot.py
- LLM throttle/retry/timeout/size caps       -> mixins/llm/limits.py
- LLM history/notes/memory/snapshot/summarization -> mixins/llm/content.py
  (composed from history.py, memory.py, snapshot.py and summarization.py)
- LLM prompt dirs/INCLUDE_* toggles          -> mixins/llm/prompt.py
- LLM sandbox (FS gate, shell wrapper)       -> mixins/llm/sandbox.py
- LLM plugin/skill/agent search dirs         -> mixins/llm/search.py
- LLM tool allowlist                         -> mixins/llm/tools.py
- Internet search (SerpAPI/Brave/SearXNG)    -> mixins/internet_search.py
- Hooks                                      -> mixins/hooks.py
- Task runtime intervals/cmd buffer          -> mixins/task_runtime.py
- CLI semantic colors (warning/error/muted)  -> mixins/cli_style.py
- Theme selection (THEME preset)             -> mixins/theme.py
"""

import os
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any, NoReturn

from zrb.config.env_field import EnvField
from zrb.config.mixins.cli_style import CLIStyleMixin
from zrb.config.mixins.foundation import FoundationMixin
from zrb.config.mixins.hooks import HooksMixin
from zrb.config.mixins.internet_search import InternetSearchMixin
from zrb.config.mixins.llm.browser import LLMBrowserMixin
from zrb.config.mixins.llm.camera import LLMCameraMixin
from zrb.config.mixins.llm.content import LLMContentMixin
from zrb.config.mixins.llm.core import LLMCoreMixin
from zrb.config.mixins.llm.dictation import LLMDictationMixin
from zrb.config.mixins.llm.emotion import LLMEmotionMixin
from zrb.config.mixins.llm.limits import LLMLimitsMixin
from zrb.config.mixins.llm.prompt import LLMPromptMixin
from zrb.config.mixins.llm.sandbox import LLMSandboxMixin
from zrb.config.mixins.llm.screenshot import LLMScreenshotMixin
from zrb.config.mixins.llm.search import LLMSearchMixin
from zrb.config.mixins.llm.speech import LLMSpeechMixin
from zrb.config.mixins.llm.tools import LLMToolsMixin
from zrb.config.mixins.llm.ui import LLMUIMixin
from zrb.config.mixins.llm.voice import LLMVoiceMixin
from zrb.config.mixins.task_runtime import TaskRuntimeMixin
from zrb.config.mixins.theme import ThemeMixin
from zrb.config.mixins.web import WebMixin
from zrb.config.retired import RETIRED_SETTING_VALUES, RETIRED_SETTINGS
from zrb.util.string.suggestion import suggest_name

# Similarity a set variable needs to count as a typo of a setting's name; a
# project's own variables under `ENV_PREFIX` must stay below it.
_TYPO_CUTOFF = 0.85


class Config(
    FoundationMixin,
    WebMixin,
    LLMCoreMixin,
    LLMUIMixin,
    LLMBrowserMixin,
    LLMCameraMixin,
    LLMScreenshotMixin,
    LLMDictationMixin,
    LLMSpeechMixin,
    LLMEmotionMixin,
    LLMVoiceMixin,
    LLMLimitsMixin,
    LLMContentMixin,
    LLMPromptMixin,
    LLMSandboxMixin,
    LLMSearchMixin,
    LLMToolsMixin,
    InternetSearchMixin,
    HooksMixin,
    TaskRuntimeMixin,
    ThemeMixin,
    CLIStyleMixin,
):
    """Global runtime configuration; mixin `__init__`s chain via `super()`."""

    def __setattr__(self, name: str, value: Any) -> None:
        """Reject an assignment to an UPPERCASE name this config does not define.

        A typo (`CFG.LLM_MODELL`) would otherwise be a silent no-op.
        `DEFAULT_*` names are exempt: mixin `__init__`s set them as instance
        attributes.
        """
        if (
            name.isupper()
            and not name.startswith("DEFAULT_")
            and not hasattr(type(self), name)
        ):
            raise AttributeError(self._unknown_knob_message(name))
        super().__setattr__(name, value)

    if not TYPE_CHECKING:  # keeps pyright flagging a mistyped `CFG.X`

        def __getattr__(self, name: str) -> NoReturn:
            """Name the closest setting when an UPPERCASE read misses.

            Only reached when normal lookup fails, so defined settings never pay.
            """
            if name.isupper() and not name.startswith("DEFAULT_"):
                raise AttributeError(self._unknown_knob_message(name))
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {name!r}"
            )

    def get_settable_field_names(self) -> list[str]:
        """Sorted names of every setting assignable via ``CFG.<name> = ...``."""
        return sorted(
            n
            for n in dir(type(self))
            if n.isupper()
            and not n.startswith("DEFAULT_")
            and _is_assignable_field(type(self), n)
        )

    def get_settable_field(self, name: str) -> "EnvField | None":
        """The `EnvField` descriptor behind settable field `name`, or None.

        Returns None when `name` is not a settable UPPERCASE `EnvField` — it
        may still be unknown, or a read-write `@property` (which has no cast).
        """
        if not name.isupper() or name.startswith("DEFAULT_"):
            return None
        attr = getattr(type(self), name, None)
        if isinstance(attr, EnvField):
            return attr
        return None

    def convert_setting_value(self, name: str, raw: str) -> object:
        """Convert `raw` to the value type of settable field `name`.

        Raises `AttributeError` (with a suggestion) when `name` is not
        settable, and `ValueError` when `raw` cannot be cast. `transform` is
        applied; a read-write `@property` gets `raw` unchanged.
        """
        if not _is_assignable_field(type(self), name):
            raise AttributeError(self._unknown_knob_message(name))
        field = getattr(type(self), name, None)
        if not isinstance(field, EnvField):
            return raw
        try:
            return field.convert(raw, self)
        except (ValueError, TypeError) as error:
            raise ValueError(
                _uncastable_setting_message(name, raw, field, error)
            ) from error

    def get_mistyped_env_keys(self) -> dict[str, str]:
        """Each set ``ENV_PREFIX``_* variable no setting reads, mapped to the
        setting it most likely meant.

        Only a close match is reported: the prefix is shared with a project's
        own variables (`DEPLOY_TARGET` under `ENV_PREFIX`), which
        `CFG.PROJECT_ENV_KEYS` rules out of the report entirely — naming one
        there only silences it, and never makes it a suggestion target.
        """
        known = sorted(
            key
            for name in dir(type(self))
            if isinstance(field := getattr(type(self), name, None), EnvField)
            for key in field.get_read_keys(self.ENV_PREFIX)
        )
        skipped = set(known) | set(self.get_retired_env_keys())
        project_keys = self.PROJECT_ENV_KEYS or []
        prefix = f"{self.ENV_PREFIX}_"
        mistyped: dict[str, str] = {}
        for key in sorted(os.environ):
            if not key.startswith(prefix) or key in skipped:
                continue
            if _is_project_env_key(key[len(prefix) :], project_keys):
                continue
            matches = suggest_name(key, known, limit=1, cutoff=_TYPO_CUTOFF)
            if matches:
                mistyped[key] = matches[0]
        return mistyped

    def get_retired_env_keys(self) -> dict[str, str]:
        """Each set variable of a setting zrb no longer reads, mapped to what
        to set instead (or why there is nothing to set).

        `CFG.PROJECT_ENV_KEYS` exempts a project's own variables here too: a
        project may legitimately reuse a name zrb has retired.
        """
        project_keys = self.PROJECT_ENV_KEYS or []
        retired: dict[str, str] = {}
        for name, instead in RETIRED_SETTINGS.items():
            if _is_project_env_key(name, project_keys):
                continue
            key = f"{self.ENV_PREFIX}_{name}"
            if key in os.environ:
                is_setting = instead.isupper() and " " not in instead
                retired[key] = f"{self.ENV_PREFIX}_{instead}" if is_setting else instead
        return retired

    def get_retired_env_values(self) -> dict[str, str]:
        """Each set value of a live setting that no longer means what it did,
        mapped to the assignment to use instead.

        The key is the variable and its value joined by `=`, so a caller can
        report the whole assignment as one line. `CFG.PROJECT_ENV_KEYS` exempts
        a project's own variables here too: a white label may read the same
        setting under a name of its own.
        """
        project_keys = self.PROJECT_ENV_KEYS or []
        retired: dict[str, str] = {}
        for name, values in RETIRED_SETTING_VALUES.items():
            if _is_project_env_key(name, project_keys):
                continue
            key = f"{self.ENV_PREFIX}_{name}"
            # The mode is read case-insensitively, so the warning matches the
            # way the value is read rather than only its exact spelling.
            value = (os.getenv(key) or "").strip().lower()
            if value in values:
                retired[f"{key}={value}"] = f"{key}={values[value]}"
        return retired

    def is_env_set(self, name: str) -> bool:
        """Whether the user set the environment variable behind `CFG.<name>`,
        as opposed to it falling back to its default.

        Raises `AttributeError` for a name that is not an `EnvField`.
        """
        field = getattr(type(self), name, None)
        if not isinstance(field, EnvField):
            raise AttributeError(f"{name} is not an environment-backed config field")
        return field.is_set(self.ENV_PREFIX)

    def _unknown_knob_message(self, name: str) -> str:
        known = self.get_settable_field_names()
        suggestions = suggest_name(name, known)
        message = f"CFG has no setting named {name!r}."
        if suggestions:
            message += " Did you mean " + " / ".join(suggestions) + "?"
        return (
            message
            + f" ({len(known)} settings; see `{self.ROOT_GROUP_NAME} config explain`.)"
        )


def _is_project_env_key(name: str, patterns: list[str]) -> bool:
    """Whether prefix-relative ``name`` is one a project claims as its own.

    A pattern is either the exact name or an `fnmatch` glob (`LLM_PROXY_*`).
    """
    return any(fnmatchcase(name, pattern) for pattern in patterns)


def _is_assignable_field(cls: type, name: str) -> bool:
    """Whether ``name`` on ``cls`` has a path for ``CFG.<name> = ...``."""
    attr = getattr(cls, name, None)
    if isinstance(attr, EnvField):
        return True
    # A read-write @property; a read-only one (e.g. LOGGER) has no setter.
    return isinstance(attr, property) and attr.fset is not None


def _uncastable_setting_message(
    name: str, raw: str, field: EnvField, error: Exception
) -> str:
    accepted = (
        "'on' or 'off'"
        if field.is_boolean
        else f"a value parseable by {field.cast_name}()"
    )
    return f"CFG.{name} = {raw!r} is not valid: expected {accepted}. ({error})"


CFG = Config()
