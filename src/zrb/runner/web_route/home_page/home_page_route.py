"""The home page at `/` and `/ui`: the root group's title and intro, and what the user may reach.

The task and group lists are filtered by the user's access, so a restricted
task never appears; building those lists is `web_util/html`'s.
"""

from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.config.web_auth_config import WebAuthConfig
from zrb.group.any_group import AnyGroup
from zrb.runner.web_route.jinja_env import get_jinja_env
from zrb.runner.web_util.branding import get_web_jargon, get_web_title
from zrb.runner.web_util.html import (
    get_html_auth_link,
    get_html_subgroup_info,
    get_html_subtask_info,
)
from zrb.runner.web_util.user import get_user_from_request

if TYPE_CHECKING:
    from fastapi import FastAPI


def serve_home_page(
    app: "FastAPI",
    root_group: AnyGroup,
    web_auth_config: WebAuthConfig,
) -> None:
    # lazy: heavy third-party
    from fastapi import Request
    from fastapi.responses import HTMLResponse

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/ui", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/ui/", response_class=HTMLResponse, include_in_schema=False)
    async def home_page_ui(request: Request) -> HTMLResponse:
        web_title = get_web_title(root_group)
        web_jargon = get_web_jargon(root_group)
        user = await get_user_from_request(web_auth_config, request)
        group_info = get_html_subgroup_info(user, "/ui/", root_group)
        task_info = get_html_subtask_info(user, "/ui/", root_group)
        auth_link = get_html_auth_link(user)
        html = (
            get_jinja_env()
            .get_template("home_page/view.html")
            .render(
                cfg=CFG,
                web_title=web_title,
                web_jargon=web_jargon,
                web_homepage_intro=CFG.WEB_HOMEPAGE_INTRO,
                group_info=group_info,
                task_info=task_info,
                auth_link=auth_link,
            )
        )
        return HTMLResponse(html)
