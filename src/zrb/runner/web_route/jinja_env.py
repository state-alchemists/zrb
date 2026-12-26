"""The Jinja environment the page templates render through, built on first use.

Templates load from this directory and HTML output is autoescaped; one
environment is shared by every route. Templates name a static file through
`static_url`, which carries the file's content hash: a changed file gets a new
URL, so no browser can keep serving its old copy.
"""

import hashlib
from pathlib import Path

import jinja2

_TEMPLATES_DIR = Path(__file__).parent
_STATIC_DIR = _TEMPLATES_DIR / "static" / "resources"
_env: jinja2.Environment | None = None
_static_hashes: dict[str, tuple[float, str]] = {}


def get_jinja_env() -> jinja2.Environment:
    global _env
    if _env is None:
        _env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(_TEMPLATES_DIR)),
            autoescape=jinja2.select_autoescape(["html"]),
        )
        _env.globals["static_url"] = get_static_url
    return _env


def get_static_url(path: str) -> str:
    """`/static/<path>`, versioned by the file's content so a change busts caches."""
    file_path = _STATIC_DIR / path
    try:
        mtime = file_path.stat().st_mtime
    except OSError:
        return f"/static/{path}"
    cached = _static_hashes.get(path)
    if cached is None or cached[0] != mtime:
        digest = hashlib.sha256(file_path.read_bytes()).hexdigest()[:12]
        cached = (mtime, digest)
        _static_hashes[path] = cached
    return f"/static/{path}?v={cached[1]}"
