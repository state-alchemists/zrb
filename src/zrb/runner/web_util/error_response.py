"""Create the JSON error a web API route answers with."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi.responses import JSONResponse

_DETAIL = {403: "Forbidden", 404: "Not found"}


def create_error_response(status_code: int, detail: str = "") -> "JSONResponse":
    """The response for *status_code*, saying *detail* or the default reason."""
    # lazy: heavy third-party
    from fastapi.responses import JSONResponse

    return JSONResponse(
        content={"detail": detail or _DETAIL[status_code]}, status_code=status_code
    )
