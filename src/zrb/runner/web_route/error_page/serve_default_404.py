"""The app-wide 404 handler, which answers in the shape the caller asked for.

A path under `/api` gets the framework's JSON error, and anything else the
rendered error page, since a browser asked for HTML.
"""

from typing import TYPE_CHECKING

from zrb.config.web_auth_config import WebAuthConfig
from zrb.group.any_group import AnyGroup
from zrb.runner.web_route.error_page.show_error_page import show_error_page
from zrb.runner.web_util.user import get_user_from_request

if TYPE_CHECKING:
    from fastapi import FastAPI


def serve_default_404(
    app: "FastAPI",
    root_group: AnyGroup,
    web_auth_config: WebAuthConfig,
) -> None:
    # lazy: heavy third-party
    from fastapi import Request
    from fastapi.exception_handlers import http_exception_handler
    from fastapi.responses import HTMLResponse, Response
    from starlette.exceptions import HTTPException

    @app.exception_handler(404)
    async def default_404(
        request: Request, exc: HTTPException
    ) -> "Response | HTMLResponse":
        if request.url.path.startswith("/api"):
            return await http_exception_handler(request, exc)
        user = await get_user_from_request(web_auth_config, request)
        return show_error_page(user, root_group, 404, "Not found")
