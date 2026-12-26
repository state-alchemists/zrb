"""Tests for jinja_env.py: static URLs carry the file's content hash."""

import os

from zrb.runner.web_route import jinja_env
from zrb.runner.web_route.jinja_env import get_jinja_env, get_static_url


def test_static_url_is_versioned_by_content(tmp_path, monkeypatch):
    """A changed file gets a new URL, so a cached copy can't be served for it."""
    monkeypatch.setattr(jinja_env, "_STATIC_DIR", tmp_path)
    monkeypatch.setattr(jinja_env, "_static_hashes", {})
    style = tmp_path / "common.css"
    style.write_text("a { color: red; }")

    first = get_static_url("common.css")
    assert first.startswith("/static/common.css?v=")
    assert get_static_url("common.css") == first

    style.write_text("a { color: blue; }")
    stat = style.stat()
    os.utime(style, (stat.st_atime, stat.st_mtime + 10))
    assert get_static_url("common.css") != first


def test_static_url_of_a_missing_file_is_unversioned(tmp_path, monkeypatch):
    monkeypatch.setattr(jinja_env, "_STATIC_DIR", tmp_path)
    assert get_static_url("nope.js") == "/static/nope.js"


def test_templates_name_static_files_through_static_url():
    html = get_jinja_env().get_template("static/base.html").render(cfg=_Cfg())
    assert "/static/common.css?v=" in html
    assert "/static/common.js?v=" in html


class _Cfg:
    WEB_COLOR = ""
    WEB_FAVICON_PATH = "/static/favicon-32x32.png"
    WEB_CSS_PATH: list[str] = []
    WEB_JS_PATH: list[str] = []
