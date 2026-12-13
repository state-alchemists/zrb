"""The Swagger UI page at `/docs`, titled from config and kept out of the OpenAPI schema.

The schema it reads is served by FastAPI at `/openapi.json`.
"""

from typing import TYPE_CHECKING

from zrb.config.config import CFG

if TYPE_CHECKING:
    from fastapi import FastAPI


def serve_docs(app: "FastAPI") -> None:
    # lazy: heavy third-party
    from fastapi.openapi.docs import get_swagger_ui_html

    @app.get("/docs", include_in_schema=False)
    async def swagger_ui_html():
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title=CFG.WEB_TITLE,
            swagger_favicon_url=CFG.WEB_FAVICON_PATH,
        )
