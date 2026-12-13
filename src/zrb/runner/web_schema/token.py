"""The token pair handed out on login and refresh, and the body that asks for a refresh."""

from pydantic import BaseModel


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class Token(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str
