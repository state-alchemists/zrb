"""The plugin API version, and the check a plugin runs before it trusts it.

Eager and light on purpose: a plugin calls `require_plugin_api` first, before
it imports anything else from `zrb.plugin`, so the check must work on a zrb
whose other names have moved. It imports no `zrb.llm` module.
"""

PLUGIN_API_VERSION = (1, 0)
"""`(major, minor)` of the surface `zrb.plugin` offers.

A new name raises the minor. A removed, renamed or re-signed name raises the
major, after a release of `DeprecationWarning` (see `lazy_exports.py`).
"""


class PluginApiError(ImportError):
    """The installed zrb and a plugin disagree about the plugin API version.

    An `ImportError`, so a plugin loaded as an init module fails the way a
    missing dependency does: with this message, at import time.
    """


def require_plugin_api(major: int, minor: int = 0, *, plugin: str = "") -> None:
    """Fail now, with directions, unless zrb offers at least API *major*.*minor*.

    Args:
        major: The API major version the plugin was written against.
        minor: The lowest minor version of that major the plugin needs.
        plugin: The plugin's name, so the message says who is asking.

    Raises:
        PluginApiError: zrb is on another major, or on the same major with a
            lower minor. The message names the plugin, what it needs, what zrb
            provides, the installed zrb version, and whether to upgrade zrb or
            the plugin.
    """
    provided_major, provided_minor = PLUGIN_API_VERSION
    if (major, minor) == (provided_major, provided_minor) or (
        major == provided_major and minor < provided_minor
    ):
        return
    if (major, minor) > PLUGIN_API_VERSION:
        remedy = "Upgrade zrb"
    else:
        remedy = f"Upgrade {plugin or 'the plugin'} to a release for plugin API {provided_major}.x"
    raise PluginApiError(
        f"{plugin or 'A plugin'} needs zrb plugin API {major}.{minor}, but zrb "
        f"{_get_zrb_version()} provides {provided_major}.{provided_minor}. "
        f"{remedy}."
    )


def _get_zrb_version() -> str:
    """The installed zrb version, read only when a message needs it."""
    # lazy: transitively heavy — config pulls importlib.metadata; only the
    # error message needs it, on a path that raises anyway.
    from zrb.config.config import CFG

    return CFG.VERSION
