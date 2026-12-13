"""`POST /api/v1/refresh-token`: a refresh token from the body or a cookie, exchanged for a new pair.

The new pair is returned and set as cookies; a missing token is a 401, and an
unusable one raises 401 while it is verified.
"""

from typing import TYPE_CHECKING

from zrb.config.web_auth_config import WebAuthConfig
from zrb.runner.web_schema.token import RefreshTokenRequest
from zrb.runner.web_util.cookie import set_auth_cookie
from zrb.runner.web_util.token import regenerate_tokens

if TYPE_CHECKING:
    from fastapi import FastAPI


def serve_refresh_token_api(app: "FastAPI", web_auth_config: WebAuthConfig) -> None:
    # lazy: heavy third-party
    from fastapi import Cookie, Response
    from fastapi.responses import JSONResponse

    @app.post("/api/v1/refresh-token")
    async def refresh_token_api(
        response: Response,
        body: RefreshTokenRequest | None = None,
        refresh_token_cookie: str = Cookie(
            None, alias=web_auth_config.refresh_token_cookie_name
        ),
    ):
        refresh_token = body.refresh_token if body else None
        if not refresh_token:
            refresh_token = refresh_token_cookie
        if not refresh_token:
            return JSONResponse(
                content={"detail": "Refresh token not provided"}, status_code=401
            )
        new_token = regenerate_tokens(web_auth_config, refresh_token)
        set_auth_cookie(web_auth_config, response, new_token)
        return new_token
