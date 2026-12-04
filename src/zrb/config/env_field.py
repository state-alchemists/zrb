"""`EnvField`: a data descriptor that maps a config attribute to an env var.

Reads honor `aliases`, convert with `cast`, and fall back to
`default_factory(host)`, an explicit `default`, or the host's `DEFAULT_<NAME>`
attribute (in that order). Writes go to `os.environ` under `write_key`,
serialized with `serialize`.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Sequence
from typing import Any, Generic, TypeVar, overload

T = TypeVar("T")
_UNSET = object()
_LOGGER = logging.getLogger(__name__)


def warn_deprecated(old: str, new: str) -> None:
    """Say once that *old* still works and should become *new*."""
    _LOGGER.warning("%s is deprecated; use %s instead.", old, new)


def on_off(value: Any) -> str:
    """Serialize a bool to the ``on``/``off`` form the existing setters wrote."""
    return "on" if value else "off"


def path_list(raw: str) -> list[str]:
    """Parse an `os.pathsep`-delimited path list (`;` on Windows, `:` elsewhere)."""
    return [part.strip() for part in raw.split(os.pathsep) if part.strip() != ""]


def expanduser_path_list(raw: str) -> list[str]:
    """Like `path_list` but `~`-expands each entry (matches LLM_PLUGIN_DIRS)."""
    return [os.path.expanduser(part) for part in path_list(raw)]


def comma_list(raw: str) -> list[str]:
    """Parse a ``,``-delimited string, stripping and dropping empty segments."""
    return [part.strip() for part in raw.split(",") if part.strip() != ""]


def comma_or_colon_list(raw: str) -> list[str]:
    """Parse a ``,``- or ``:``-delimited string (e.g. module names, which never
    contain either)."""
    return [part.strip() for part in raw.replace(":", ",").split(",") if part.strip()]


def path_list_join(value: Sequence[str]) -> str:
    return os.pathsep.join(value)


def comma_join(value: list[str]) -> str:
    return ",".join(value)


def json_object(raw: str) -> dict[str, str]:
    """Parse a JSON object of strings (``{"Read": "Reading a file."}``);
    empty is ``{}``. Its order is kept, for settings matched in order."""
    if not raw.strip():
        return {}
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(
            f'expected a JSON object of strings like {{"key": "text"}}, got {raw!r}'
        )
    return {str(key): str(text) for key, text in value.items()}


def json_dump(value: dict[str, str]) -> str:
    return json.dumps(value, ensure_ascii=False)


class EnvField(Generic[T]):
    """Descriptor mapping a `CFG` attribute to a prefixed environment variable.

    Parameters
    ----------
    cast:
        Callable applied to the raw string on read (e.g. ``int``, ``float``,
        ``to_boolean``, ``path_list``). Defaults to ``str`` (identity).
    transform:
        Optional ``callable(value, host) -> value`` applied after ``cast``, for
        values that depend on sibling config (e.g. clamping a token threshold
        against ``LLM_MAX_TOKEN_PER_MINUTE``). Applied by reads and
        :meth:`convert`.
    serialize:
        Callable applied to a non-``str`` value on write before storing in
        os.environ (e.g. ``on_off``, ``path_list_join``). Defaults to ``str``.
        A ``str`` value is the env text itself, so it is stored as written.
    aliases:
        Env-var names (without prefix) to try in order on read. Defaults to
        ``[attribute_name]``.
    write_key:
        Env-var name (without prefix) the setter writes to. Defaults to the
        attribute name. Use this when read and write keys differ.
    default:
        Explicit fallback string when no env var is set. Takes precedence over
        the ``DEFAULT_<NAME>`` attribute but not over ``default_factory``.
    default_factory:
        ``callable(host) -> str`` computing the fallback at read time (for
        defaults that depend on other config, e.g. a dir derived from
        ``ROOT_GROUP_NAME``). Highest precedence.
    fallback:
        Value returned when ``cast`` raises ``ValueError`` or ``TypeError``
        (e.g. an env var set to ``"abc"`` with ``cast=int``). Lets fields
        degrade gracefully instead of raising. Unset by default (re-raises).
        It answers a bad value only: an unset setting reads its declared
        default (``DEFAULT_<NAME>``), which ``zrb config explain`` shows.
    nullable:
        When ``True``, an unset/empty value reads as ``None`` and assigning
        ``None`` deletes the env var instead of writing ``"None"``.
    no_prefix:
        When ``True``, the env var is read and written under its bare name with
        no ``ENV_PREFIX`` (e.g. ``BRAVE_API_KEY`` rather than
        ``ENV_PREFIX``_BRAVE_API_KEY).
        Pair with ``aliases``/``write_key`` for internal names such as
        ``_ZRB_CUSTOM_VERSION``.
    secret:
        When ``True``, the value is sensitive and displayed only as
        ``[set]``/``[unset]`` (e.g. by ``zrb config explain``).
    doc:
        Docstring surfaced as the descriptor's ``__doc__``.
    """

    def __init__(
        self,
        cast: Callable[[str], T] = str,
        *,
        transform: Callable[[T, Any], T] | None = None,
        serialize: Callable[[Any], str] = str,
        aliases: list[str] | None = None,
        write_key: str | None = None,
        default: Any = _UNSET,
        default_factory: Callable[[Any], str] | None = None,
        fallback: Any = _UNSET,
        nullable: bool = False,
        no_prefix: bool = False,
        secret: bool = False,
        doc: str = "",
    ):
        self._cast = cast
        self._transform = transform
        self._serialize = serialize
        self._aliases = aliases
        self._write_key = write_key
        self._default = default
        self._default_factory = default_factory
        self._fallback = fallback
        self._nullable = nullable
        self._no_prefix = no_prefix
        self._secret = secret
        self.__doc__ = doc

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = name
        self._read_names = self._aliases if self._aliases is not None else [name]
        self._write_name = self._write_key if self._write_key is not None else name
        if self._write_name in self._read_names:
            self._read_names = [
                self._write_name,
                *[alias for alias in self._read_names if alias != self._write_name],
            ]

    @property
    def secret(self) -> bool:
        """Whether this field holds a sensitive value that must not be displayed."""
        return self._secret

    def env_key(self, prefix: str) -> str:
        """Full environment variable name this field writes to, given a prefix."""
        if self._no_prefix:
            return self._write_name
        return f"{prefix}_{self._write_name}"

    def get_read_keys(self, prefix: str) -> list[str]:
        """Every environment variable name this field reads, aliases included."""
        return [
            name if self._no_prefix else f"{prefix}_{name}" for name in self._read_names
        ]

    def is_set(self, prefix: str) -> bool:
        """Whether any env var this field reads (aliases included) is present.

        Unlike the value, this tells whether the user chose it rather than
        the default. Reach it through ``CFG.is_env_set(name)``.
        """
        return any(key in os.environ for key in self.get_read_keys(prefix))

    def get_default(self, host: object) -> str:
        """The raw text this field falls back to when no env var is set."""
        return self._resolve_default(host)

    def serialize(self, value: Any) -> str:
        """Render *value* the way this field writes it to the environment."""
        return self._serialize(value)

    def cast(self, raw: str) -> T:
        """Convert a raw string to this field's value type (the read-side cast)."""
        return self._cast(raw)

    def convert(self, raw: str, host: object) -> T:
        """Convert `raw` the way a read does: ``cast``, then ``transform``
        against *host*, so an assigned value matches what the next read returns.
        """
        value = self._cast(raw)
        if self._transform is not None:
            value = self._transform(value, host)
        return value

    @property
    def cast_name(self) -> str:
        """Name of the callable that casts a raw string to this field's value."""
        return self._cast.__name__

    @property
    def is_boolean(self) -> bool:
        """Whether this field accepts an on/off-style boolean string (it
        serializes through :func:`on_off`)."""
        return self._serialize is on_off

    def _read_raw(self, obj: Any) -> tuple[str, str | None]:
        """The raw value and the key that supplied it, or the default and None."""
        # An empty alias is unset, not a value: continue to the next alias
        # instead of letting the empty string shadow a set lower-priority name.
        for name in self._read_names:
            key = name if self._no_prefix else f"{obj.ENV_PREFIX}_{name}"
            value = os.getenv(key, None)
            if value:
                return value, key
        return self._resolve_default(obj), None

    def _resolve_default(self, obj: Any) -> str:
        if self._default_factory is not None:
            return self._default_factory(obj)
        if self._default is not _UNSET:
            return self._default
        return getattr(obj, f"DEFAULT_{self._name}", "")

    @overload
    def __get__(self, obj: None, objtype: type | None = None) -> "EnvField[T]": ...

    @overload
    def __get__(self, obj: object, objtype: type | None = None) -> T: ...

    def __get__(self, obj: Any, objtype: type | None = None) -> Any:
        if obj is None:
            return self
        raw, source_key = self._read_raw(obj)
        if self._nullable and not raw:
            return None
        if not raw:
            # An empty env var (`export ENV_PREFIX_WEB_HTTP_PORT=`) counts as
            # unset, rather than failing an int("")-style cast.
            raw = self._resolve_default(obj)
        try:
            value = self._cast(raw)
        except (ValueError, TypeError) as e:
            if self._fallback is not _UNSET:
                return self._fallback
            keys = self.get_read_keys(obj.ENV_PREFIX)
            key = source_key or next((k for k in keys if k in os.environ), keys[0])
            raise ValueError(f"{key}={raw!r}: {e}") from e
        if self._transform is not None:
            value = self._transform(value, obj)
        return value

    def __set__(self, obj: Any, value: Any) -> None:
        key = self.env_key(obj.ENV_PREFIX)
        if value is None:
            if self._nullable:
                os.environ.pop(key, None)
                return
            raise ValueError(
                f"CFG.{self._name} cannot be None — this setting has no null form. "
                f"Assign a {self._cast.__name__} value instead."
            )
        # A str is the env text, so it is stored as written: a value serializer
        # would walk its characters instead (`",".join`), not its value.
        raw = value if isinstance(value, str) else self._serialize(value)
        try:
            cast_value = self._cast(raw)
        except (ValueError, TypeError) as error:
            raise ValueError(
                f"CFG.{self._name} = {value!r} is not valid: it stores "
                f"{raw!r}, which {self._cast.__name__}() rejects ({error})."
            ) from error
        # A non-str value must read back as itself through serialize + cast.
        # The transform is checked separately: it may legitimately normalize or
        # clamp (a token threshold against its cap), so its result is allowed to
        # differ from the assigned value.
        if cast_value != value and not isinstance(value, str):
            raise ValueError(
                f"CFG.{self._name} = {value!r} is not a value this field can "
                f"round-trip: it serializes to {raw!r}, which reads back as "
                f"{cast_value!r}. Assign a {self._cast.__name__}-shaped "
                "value instead (e.g. a model name string, not a Model object)."
            )
        if self._transform is not None:
            try:
                self._transform(cast_value, obj)
            except (ValueError, TypeError) as error:
                raise ValueError(
                    f"CFG.{self._name} = {value!r} is not valid: its "
                    f"transform fails on {raw!r} ({error})."
                ) from error
        os.environ[key] = raw
