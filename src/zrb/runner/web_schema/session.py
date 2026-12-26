"""The bodies the task-session API answers with: a created run, and one run's log."""

from pydantic import BaseModel

from zrb.session_state_log.session_state_log import SessionStateLog


class NewSessionResponse(BaseModel):
    session_name: str


class TaskSessionResponse(SessionStateLog):
    """One run's stored state, and whether this server is still running it.

    A run whose server stopped stays unfinished on disk forever; `is_running`
    is how a page tells it from a run that is only slow, and stops waiting.
    """

    is_running: bool = False
