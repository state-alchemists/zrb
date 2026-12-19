"""The web auth settings in one object, each falling back to its live `CFG` value.

A constructor argument pins a value, which is how a caller or a test runs
against its own auth; the rest read through, so a setting changed at run time
is seen. The user list is assembled here from the super admin, the guest and
the users added, and a lookup callback may answer before it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

from zrb.config.config import CFG

if TYPE_CHECKING:
    from zrb.runner.web_schema.user import User
    from zrb.task.any_task import AnyTask

T = TypeVar("T")


class WebAuthConfig:
    def __init__(
        self,
        secret_key: str | None = None,
        access_token_expire_minutes: int | None = None,
        refresh_token_expire_minutes: int | None = None,
        access_token_cookie_name: str | None = None,
        refresh_token_cookie_name: str | None = None,
        enable_auth: bool | None = None,
        secure_cookies: bool | None = None,
        super_admin_username: str | None = None,
        super_admin_password: str | None = None,
        guest_username: str | None = None,
        guest_accessible_tasks: list[AnyTask | str] | None = None,
        find_user_by_username: Callable[[str], "User | None"] | None = None,
    ):
        self._secret_key = secret_key
        self._access_token_expire_minutes = access_token_expire_minutes
        self._refresh_token_expire_minutes = refresh_token_expire_minutes
        self._access_token_cookie_name = access_token_cookie_name
        self._refresh_token_cookie_name = refresh_token_cookie_name
        self._enable_auth = enable_auth
        self._secure_cookies = secure_cookies
        self._super_admin_username = super_admin_username
        self._super_admin_password = super_admin_password
        self._guest_username = guest_username
        self._user_list: list["User"] = []
        self._guest_accessible_tasks = (
            guest_accessible_tasks if guest_accessible_tasks is not None else []
        )
        self._find_user_by_username = find_user_by_username

    @property
    def secret_key(self) -> str:
        return self._override_or(self._secret_key, CFG.WEB_SECRET_KEY)

    @secret_key.setter
    def secret_key(self, secret_key: str):
        self._secret_key = secret_key

    @property
    def access_token_expire_minutes(self) -> int:
        return self._override_or(
            self._access_token_expire_minutes,
            CFG.WEB_AUTH_ACCESS_TOKEN_EXPIRE_MINUTES,
        )

    @access_token_expire_minutes.setter
    def access_token_expire_minutes(self, minutes: int):
        self._access_token_expire_minutes = minutes

    @property
    def refresh_token_expire_minutes(self) -> int:
        return self._override_or(
            self._refresh_token_expire_minutes,
            CFG.WEB_AUTH_REFRESH_TOKEN_EXPIRE_MINUTES,
        )

    @refresh_token_expire_minutes.setter
    def refresh_token_expire_minutes(self, minutes: int):
        self._refresh_token_expire_minutes = minutes

    @property
    def access_token_cookie_name(self) -> str:
        return self._override_or(
            self._access_token_cookie_name, CFG.WEB_ACCESS_TOKEN_COOKIE_NAME
        )

    @access_token_cookie_name.setter
    def access_token_cookie_name(self, name: str):
        self._access_token_cookie_name = name

    @property
    def refresh_token_cookie_name(self) -> str:
        return self._override_or(
            self._refresh_token_cookie_name, CFG.WEB_REFRESH_TOKEN_COOKIE_NAME
        )

    @refresh_token_cookie_name.setter
    def refresh_token_cookie_name(self, name: str):
        self._refresh_token_cookie_name = name

    @property
    def enable_auth(self) -> bool:
        return self._override_or(self._enable_auth, CFG.WEB_AUTH_ENABLED)

    @enable_auth.setter
    def enable_auth(self, enable: bool):
        self._enable_auth = enable

    @property
    def secure_cookies(self) -> bool:
        return self._override_or(
            self._secure_cookies, CFG.WEB_AUTH_SECURE_COOKIES_ENABLED
        )

    @secure_cookies.setter
    def secure_cookies(self, secure: bool):
        self._secure_cookies = secure

    @property
    def super_admin_username(self) -> str:
        return self._override_or(
            self._super_admin_username, CFG.WEB_SUPER_ADMIN_USERNAME
        )

    @super_admin_username.setter
    def super_admin_username(self, username: str):
        self._super_admin_username = username

    @property
    def super_admin_password(self) -> str:
        return self._override_or(
            self._super_admin_password, CFG.WEB_SUPER_ADMIN_PASSWORD
        )

    @super_admin_password.setter
    def super_admin_password(self, password: str):
        self._super_admin_password = password

    @property
    def guest_username(self) -> str:
        return self._override_or(self._guest_username, CFG.WEB_GUEST_USERNAME)

    @guest_username.setter
    def guest_username(self, username: str):
        self._guest_username = username

    @property
    def guest_accessible_tasks(self) -> list[AnyTask | str]:
        return self._guest_accessible_tasks

    @guest_accessible_tasks.setter
    def guest_accessible_tasks(self, tasks: list[AnyTask | str]):
        self._guest_accessible_tasks = tasks

    @property
    def find_user_by_username_callback(self) -> Callable[[str], "User | None"] | None:
        return self._find_user_by_username

    @find_user_by_username_callback.setter
    def find_user_by_username_callback(
        self, find_user_by_username: Callable[[str], "User | None"]
    ):
        self._find_user_by_username = find_user_by_username

    @property
    def default_user(self) -> "User":

        if self.enable_auth:
            return _get_user_class()(
                username=self.guest_username,
                password="",
                is_guest=True,
                accessible_tasks=self.guest_accessible_tasks,
            )
        return _get_user_class()(
            username=self.guest_username,
            password="",
            is_guest=True,
            is_super_admin=True,
        )

    @property
    def super_admin(self) -> "User":

        return _get_user_class()(
            username=self.super_admin_username,
            password=self.super_admin_password,
            is_super_admin=True,
        )

    @property
    def user_list(self) -> list["User"]:
        if not self.enable_auth:
            return [self.default_user]
        return self._user_list + [self.super_admin, self.default_user]

    def add_user(self, user: "User"):
        duplicates = [
            existing_user
            for existing_user in self.user_list
            if existing_user.username == user.username
        ]
        if len(duplicates) > 0:
            raise ValueError(f"User already exists {user.username}")
        self._user_list.append(user)

    def find_user_by_username(self, username: str) -> "User | None":
        user = None
        if self._find_user_by_username is not None:
            user = self._find_user_by_username(username)
        if user is None:
            user = next((u for u in self.user_list if u.username == username), None)
        return user

    def _override_or(self, override: T | None, cfg_value: T) -> T:
        """The constructor override if set, else the live `CFG` value."""
        return override if override is not None else cfg_value


web_auth_config = WebAuthConfig()


def _get_user_class() -> type["User"]:
    # lazy: transitively heavy -- web_schema/user.py declares a pydantic model,
    # so importing it eagerly pulled pydantic.main and the schema-construction
    # machinery into every `import zrb`. Every annotation in this
    # module is already a string, so these three constructions are the only
    # sites that need the real class.
    from zrb.runner.web_schema.user import User

    return User
