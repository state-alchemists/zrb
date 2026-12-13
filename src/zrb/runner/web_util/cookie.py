"""Writing the access and refresh tokens onto a response as cookies.

Both are `HttpOnly` and `SameSite=Lax`, with `Secure` following config because
forcing it would break a plain-HTTP deployment. Clearing them is the logout
API's.
"""

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from zrb.config.web_auth_config import WebAuthConfig
from zrb.runner.web_schema.token import Token

if TYPE_CHECKING:
    from fastapi import Response


def set_auth_cookie(web_auth_config: WebAuthConfig, response: "Response", token: Token):
    access_token_max_age = web_auth_config.access_token_expire_minutes * 60
    refresh_token_max_age = web_auth_config.refresh_token_expire_minutes * 60
    now = datetime.now(timezone.utc)
    # Configurable: a forced Secure flag breaks plain-HTTP deployments.
    secure = web_auth_config.secure_cookies
    response.set_cookie(
        key=web_auth_config.access_token_cookie_name,
        value=token.access_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=access_token_max_age,
        expires=now + timedelta(seconds=access_token_max_age),
    )
    response.set_cookie(
        key=web_auth_config.refresh_token_cookie_name,
        value=token.refresh_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=refresh_token_max_age,
        expires=now + timedelta(seconds=refresh_token_max_age),
    )
