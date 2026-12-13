"""`POST /api/v1/login`: credentials in, the token pair returned and set as cookies.

A rejected login is answered 400 with a message that does not say which of the
two was wrong. Minting the tokens is `web_util/token`'s.
"""

from typing import TYPE_CHECKING, Annotated

from zrb.config.web_auth_config import WebAuthConfig
from zrb.runner.web_util.cookie import set_auth_cookie
from zrb.runner.web_util.token import generate_tokens_by_credentials

if TYPE_CHECKING:
    from fastapi import FastAPI


def serve_login_api(app: "FastAPI", web_auth_config: WebAuthConfig) -> None:
    # lazy: heavy third-party
    from fastapi import Depends, Response
    from fastapi.responses import JSONResponse
    from fastapi.security import OAuth2PasswordRequestForm

    @app.post("/api/v1/login")
    async def login_api(
        response: Response, form_data: Annotated[OAuth2PasswordRequestForm, Depends()]
    ):
        token = generate_tokens_by_credentials(
            web_auth_config=web_auth_config,
            username=form_data.username,
            password=form_data.password,
        )
        if token is None:
            return JSONResponse(
                content={"detail": "Incorrect username or password"}, status_code=400
            )
        set_auth_cookie(web_auth_config, response, token)
        return token
