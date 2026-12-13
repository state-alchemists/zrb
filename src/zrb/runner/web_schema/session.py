"""The body a created task session is answered with."""

from pydantic import BaseModel


class NewSessionResponse(BaseModel):
    session_name: str
