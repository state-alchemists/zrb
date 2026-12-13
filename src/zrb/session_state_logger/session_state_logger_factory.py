"""The one state sink the process shares.

It is built at import from `CFG`, but every value it is given is a callable, so a
configuration change is read when a session is written rather than at import."""

from zrb.config.config import CFG
from zrb.session_state_logger.file_session_state_logger import FileSessionStateLogger
from zrb.util.todo.duration import parse_duration

session_state_logger = FileSessionStateLogger(
    lambda: CFG.SESSION_LOG_DIR,
    retention_seconds=lambda: parse_duration(
        CFG.SESSION_LOG_RETENTION or "", f"{CFG.ENV_PREFIX}_SESSION_LOG_RETENTION"
    ),
    prune_interval_seconds=lambda: parse_duration(
        CFG.SESSION_LOG_PRUNE_INTERVAL or "",
        f"{CFG.ENV_PREFIX}_SESSION_LOG_PRUNE_INTERVAL",
    ),
)
