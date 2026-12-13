"""One environment variable, declared on a task.

`os_name` names the OS variable read when it differs from the name on the
context, and `link_to_os` decides whether the OS is consulted at all before the
declared default applies. Several at once is `EnvMap`'s; a file is `EnvFile`'s."""

import os

from zrb.attr.type import StrAttr
from zrb.context.any_shared_context import AnySharedContext
from zrb.env.any_env import AnyEnv
from zrb.util.attr import get_str_attr


class Env(AnyEnv):
    def __init__(
        self,
        name: str,
        default: StrAttr = "",
        link_to_os: bool = True,
        os_name: str | None = None,
    ):
        """Declare a single environment variable for a task.

        Args:
            name: Variable name as the task sees it on `ctx.env`.
            default: Value used when the OS does not provide one. A literal, a
                `Tpl` rendered against the context, or a callable taking it.
            link_to_os: Whether to read the value from the OS environment. When
                False, only `default` is used.
            os_name: OS variable to read instead of `name`, letting a task see
                `DB_HOST` while the environment supplies `PROD_DB_HOST`.
                Ignored when `link_to_os` is False.
        """
        self._name = name
        self._default = default
        self._link_to_os = link_to_os
        self._os_name = os_name

    @property
    def name(self) -> str:
        """The variable's name on `ctx.env`."""
        return self._name

    @property
    def default(self) -> StrAttr:
        """The value used when the OS does not provide one."""
        return self._default

    @property
    def link_to_os(self) -> bool:
        """Whether the value is read from the OS environment."""
        return self._link_to_os

    @property
    def os_name(self) -> str | None:
        """The OS variable read instead of `name`, if one was set."""
        return self._os_name

    def update_context(self, shared_ctx: AnySharedContext):
        if self._link_to_os:
            os_name = self._name if self._os_name is None else self._os_name
            value = os.environ.get(os_name)
            if value is None:
                value = self._get_default_value(shared_ctx)
        else:
            value = self._get_default_value(shared_ctx)
        shared_ctx.env[self._name] = value

    def _get_default_value(self, shared_ctx: AnySharedContext) -> str:
        return get_str_attr(shared_ctx, self._default, "")
