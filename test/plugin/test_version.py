"""`require_plugin_api` fails at import time, with directions, on a mismatch.

A plugin calls it before anything else from `zrb.plugin`. The message is the
only thing a user sees when a plugin and zrb have drifted apart, so it must say
who is asking, what each side has, and which side to upgrade.
"""

import pytest

import zrb
import zrb.plugin
from zrb.plugin.version import PluginApiError, require_plugin_api

MAJOR, MINOR = zrb.plugin.PLUGIN_API_VERSION


def test_the_version_is_a_major_minor_pair_of_ints():
    assert isinstance(MAJOR, int) and isinstance(MINOR, int)
    assert MAJOR >= 1


def test_the_core_facade_exports_the_version_trio_unchanged():
    assert zrb.plugin.PLUGIN_API_VERSION == (MAJOR, MINOR)
    assert zrb.plugin.PluginApiError is PluginApiError
    assert zrb.plugin.require_plugin_api is require_plugin_api


def test_the_provided_version_and_older_minors_pass():
    require_plugin_api(MAJOR)
    require_plugin_api(MAJOR, MINOR)
    require_plugin_api(MAJOR, 0, plugin="zrb-demo")


def test_a_newer_minor_asks_to_upgrade_zrb():
    with pytest.raises(PluginApiError) as excinfo:
        require_plugin_api(MAJOR, MINOR + 1, plugin="zrb-demo")

    message = str(excinfo.value)
    assert "zrb-demo" in message
    assert f"{MAJOR}.{MINOR + 1}" in message
    assert f"provides {MAJOR}.{MINOR}" in message
    assert zrb.CFG.VERSION in message
    assert "Upgrade zrb." in message


def test_a_newer_major_asks_to_upgrade_zrb():
    with pytest.raises(PluginApiError, match="Upgrade zrb"):
        require_plugin_api(MAJOR + 1)


def test_an_older_major_asks_to_upgrade_the_plugin():
    with pytest.raises(PluginApiError) as excinfo:
        require_plugin_api(MAJOR - 1, plugin="zrb-demo")

    message = str(excinfo.value)
    assert "Upgrade zrb-demo" in message
    assert f"plugin API {MAJOR}.x" in message


def test_an_unnamed_plugin_is_still_addressed():
    with pytest.raises(PluginApiError, match="A plugin needs"):
        require_plugin_api(MAJOR + 1)
    with pytest.raises(PluginApiError, match="Upgrade the plugin"):
        require_plugin_api(MAJOR - 1)


def test_the_error_is_an_import_error():
    """So a plugin loaded through `ZRB_INIT_MODULES` fails like a missing dependency."""
    assert issubclass(PluginApiError, ImportError)
