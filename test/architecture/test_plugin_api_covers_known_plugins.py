"""`zrb.plugin` offers what the plugins that exist actually import.

`plugin_needs.json` is read off the real source of the four plugin repositories
(`zrb-avatar`, `zrb-board`, `zrb-nudge`, `zrb-cli-model`) and of the user config
(`borg`), one consumer per entry. Three things are checked against it, each of
which fails silently otherwise:

* every need has a home: a name a plugin imports from `zrb.plugin*` is in that
  facade's `__all__` and resolves; a name it takes from the top-level `zrb` is in
  `zrb.__all__`. Dropping one breaks a plugin at import time, on a machine this
  suite never sees.
* every import that stays outside the API still resolves, so the "not covered"
  list cannot rot into a list of paths that no longer exist.
* every export has a reason to exist: a known consumer, or a line saying why not
  yet. Without it the surface grows by guesses and is promised forever.

A plugin that gains a new import adds it to the manifest in the same change, which
is how a gap in the API is found before the plugin fails.
"""

import importlib
import json
from pathlib import Path

import pytest

import zrb
import zrb.plugin
import zrb.plugin.media
import zrb.plugin.ui

MANIFEST = json.loads(
    (Path(__file__).parent / "plugin_needs.json").read_text(encoding="utf-8")
)
CONSUMERS = MANIFEST["consumers"]
FACADES = {
    module.__name__: module for module in (zrb.plugin, zrb.plugin.ui, zrb.plugin.media)
}


def _needs() -> list[tuple[str, str, str]]:
    return [
        (consumer, module, name)
        for consumer, spec in CONSUMERS.items()
        for module, names in spec["plugin_api"].items()
        for name in names
    ]


@pytest.mark.parametrize(
    ("consumer", "module", "name"), _needs(), ids=lambda value: str(value)
)
def test_a_name_a_plugin_imports_is_exported_by_its_facade(consumer, module, name):
    facade = FACADES[module]

    assert name in facade.__all__, (
        f"{consumer} imports {name} from {module}, which does not export it. "
        "Add it to the facade (and the snapshot, with a minor version bump) or "
        "correct the manifest."
    )
    assert getattr(facade, name) is not None


def test_every_manifest_facade_is_a_real_one():
    named = {module for spec in CONSUMERS.values() for module in spec["plugin_api"]}

    assert named <= set(FACADES), f"unknown facade(s): {sorted(named - set(FACADES))}"


def test_every_top_level_name_a_plugin_takes_is_public_zrb_api():
    missing = sorted(
        f"{consumer}: zrb.{name}"
        for consumer, spec in CONSUMERS.items()
        for name in spec["zrb_public"]
        if name not in zrb.__all__
    )

    assert not missing, f"not in zrb.__all__ any more: {missing}"


def _outside() -> list[tuple[str, str]]:
    return [
        (consumer, target)
        for consumer, spec in CONSUMERS.items()
        for target in spec["outside_plugin_api"]
    ]


@pytest.mark.parametrize(
    ("consumer", "target"), _outside(), ids=lambda value: str(value)
)
def test_an_import_left_outside_the_api_still_resolves(consumer, target):
    module_name, _, name = target.partition(":")
    module = importlib.import_module(module_name)

    assert hasattr(module, name), (
        f"{consumer} is recorded as importing {target}, which is gone. Remove "
        "the entry, or point it at the plugin API name that replaced it."
    )


def test_a_name_left_outside_the_api_is_not_one_the_api_already_offers():
    offered = {name for facade in FACADES.values() for name in facade.__all__}
    redundant = sorted(
        f"{consumer}: {target}"
        for consumer, target in _outside()
        if target.rpartition(":")[2] in offered
    )

    assert (
        not redundant
    ), f"{redundant} is available from zrb.plugin: move it to `plugin_api`."


def test_every_export_has_a_known_consumer_or_a_stated_reason():
    consumed = {
        (module, name)
        for spec in CONSUMERS.values()
        for module, names in spec["plugin_api"].items()
        for name in names
    }
    unexplained = sorted(
        f"{module}.{name}"
        for module, facade in FACADES.items()
        for name in facade.__all__
        if (module, name) not in consumed
        and name not in MANIFEST["without_a_known_consumer"]
    )

    assert not unexplained, (
        f"No known plugin imports {unexplained}. Add a consumer to "
        "plugin_needs.json, or a line to `without_a_known_consumer` saying why "
        "the name is offered anyway; an export is a promise kept for a major "
        "version."
    )


def test_a_reason_is_not_kept_for_a_name_that_gained_a_consumer_or_left_the_api():
    consumed = {
        name
        for spec in CONSUMERS.values()
        for names in spec["plugin_api"].values()
        for name in names
    }
    exported = {name for facade in FACADES.values() for name in facade.__all__}
    stale = sorted(
        name
        for name in MANIFEST["without_a_known_consumer"]
        if name in consumed or name not in exported
    )

    assert not stale, f"`without_a_known_consumer` lists {stale}: remove the line."
