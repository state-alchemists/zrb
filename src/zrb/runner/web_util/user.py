"""The user a request is served as: bearer token first, then the access cookie, then the guest default.

Verifying a token is here, including refusing a refresh token, while minting
one is `web_util/token`'s. With auth off every request is the default user.
"""

from typing import TYPE_CHECKING

import jwt

from zrb.config.web_auth_config import WebAuthConfig
from zrb.runner.web_schema.user import User

if TYPE_CHECKING:
    from fastapi import Request


def get_user_by_credentials(
    web_auth_config: WebAuthConfig, username: str, password: str
) -> User | None:
    user = web_auth_config.find_user_by_username(username)
    if user is None or not user.is_password_match(password):
        return None
    return user


async def get_user_from_request(
    web_auth_config: WebAuthConfig, request: "Request"
) -> User:
    # lazy: heavy third-party
    from fastapi.security import OAuth2PasswordBearer

    if not web_auth_config.enable_auth:
        return web_auth_config.default_user
    get_bearer_token = OAuth2PasswordBearer(tokenUrl="/api/v1/login", auto_error=False)
    bearer_token = await get_bearer_token(request)
    token_user = _get_user_from_token(web_auth_config, bearer_token)
    if token_user is not None:
        return token_user
    cookie_user = _get_user_from_cookie(web_auth_config, request)
    if cookie_user is not None:
        return cookie_user
    return web_auth_config.default_user


def _get_user_from_cookie(
    web_auth_config: WebAuthConfig, request: "Request"
) -> User | None:
    token = request.cookies.get(web_auth_config.access_token_cookie_name)
    if token:
        return _get_user_from_token(web_auth_config, token)
    return None


def _get_user_from_token(
    web_auth_config: WebAuthConfig, token: str | None
) -> User | None:
    if token is None:
        return None
    try:
        payload = jwt.decode(
            token,
            web_auth_config.secret_key,
            algorithms=["HS256"],
            options={"require": ["exp", "sub"]},
        )
        # Refresh tokens share the secret and claims; reject them here.
        if payload.get("type") != "access":
            return None
        username: str | None = payload.get("sub")
        if username is None:
            return None
        user = web_auth_config.find_user_by_username(username)
        if user is None:
            return None
        return user
    except jwt.InvalidTokenError:
        return None
