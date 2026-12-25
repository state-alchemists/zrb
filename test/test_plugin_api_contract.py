"""Golden-file contract for the `zrb.plugin` API a plugin builds against.

`zrb.plugin`, `zrb.plugin.ui` and `zrb.plugin.media` are what plugins in other
repositories import instead of zrb's internals, so their promise is stronger
than `zrb.*`'s: a plugin cannot be fixed in the same diff. The snapshot pins,
per module, `__all__` and for every name what a caller can break on:

  * its kind (function, coroutine function, class, enum, dataclass, ...)
  * function and constructor parameters: name, order, kind, has-a-default
  * the public members of a class, the members of an enum, the fields of a
    dataclass or pydantic model, the keys of a `TypedDict`
  * `PLUGIN_API_VERSION` itself

A change is judged by what it does to a plugin: **breaking** (a name, member,
field or parameter removed, a kind or signature changed) needs a new *major*
in `PLUGIN_API_VERSION`; **additive** (anything new) needs at least a new
*minor*. The snapshot cannot be regenerated across that line, so removing a
name and running `UPDATE_API_SNAPSHOT=1` does not quietly accept the removal:

    UPDATE_API_SNAPSHOT=1 pytest test/test_plugin_api_contract.py

Helpers shared with `test_public_api_contract.py` are in `api_surface.py`.
"""

import dataclasses
import enum
import inspect
import json
import os
import pathlib
import typing

import pytest
from api_surface import class_init_of, public_members, signature_of

import zrb.plugin
import zrb.plugin.media
import zrb.plugin.ui

SNAPSHOT_PATH = pathlib.Path(__file__).parent / "plugin_api_snapshot.json"
FACADES = (zrb.plugin, zrb.plugin.ui, zrb.plugin.media)


def describe_export(obj: object) -> dict:
    """What a plugin can break on in one export, as plain JSON."""
    if inspect.isclass(obj):
        return _describe_class(obj)
    if inspect.iscoroutinefunction(obj):
        return {"kind": "coroutine function", "signature": signature_of(obj)}
    if inspect.isfunction(obj):
        return {"kind": "function", "signature": signature_of(obj)}
    if isinstance(obj, tuple):
        return {"kind": "tuple", "value": list(obj)}
    return {"kind": f"instance of {type(obj).__name__}"}


def _describe_class(cls: type) -> dict:
    if issubclass(cls, enum.Enum):
        return {"kind": "enum", "members": sorted(cls.__members__)}
    if typing.is_typeddict(cls):
        required = sorted(getattr(cls, "__required_keys__", ()))
        return {
            "kind": "typeddict",
            "keys": sorted(typing.get_type_hints(cls)),
            "required": required,
        }
    described: dict = {
        "kind": "class",
        "init": class_init_of(cls),
        "members": public_members(cls),
    }
    if dataclasses.is_dataclass(cls):
        described["kind"] = "dataclass"
        described["fields"] = sorted(
            f"{field.name}:{int(_has_default(field))}"
            for field in dataclasses.fields(cls)
        )
    model_fields = getattr(cls, "model_fields", None)
    if isinstance(model_fields, dict):
        described["kind"] = "model"
        described["fields"] = sorted(
            f"{name}:{int(not field.is_required())}"
            for name, field in model_fields.items()
        )
    return described


def _has_default(field: dataclasses.Field) -> bool:
    return (
        field.default is not dataclasses.MISSING
        or field.default_factory is not dataclasses.MISSING
    )


def build_surface() -> dict:
    """Snapshot every facade's export list and what each name is."""
    modules = {}
    for module in FACADES:
        names = sorted(module.__all__)
        modules[module.__name__] = {
            "__all__": names,
            "names": {name: describe_export(getattr(module, name)) for name in names},
        }
    return {
        "plugin_api_version": list(zrb.plugin.PLUGIN_API_VERSION),
        "modules": modules,
    }


def classify_changes(old: dict, new: dict) -> tuple[list[str], list[str]]:
    """(breaking, additive) differences going from *old* to *new*, by name."""
    breaking: list[str] = []
    additive: list[str] = []
    for module, before in old["modules"].items():
        after = new["modules"].get(module, {"names": {}})
        for name, spec in before["names"].items():
            where = f"{module}.{name}"
            if name not in after["names"]:
                breaking.append(f"{where}: removed")
                continue
            _classify_name(where, spec, after["names"][name], breaking, additive)
        additive.extend(
            f"{module}.{name}: added"
            for name in after["names"]
            if name not in before["names"]
        )
    additive.extend(
        f"{module}: new module"
        for module in new["modules"]
        if module not in old["modules"]
    )
    return breaking, additive


def _classify_name(
    where: str, old: dict, new: dict, breaking: list[str], additive: list[str]
) -> None:
    if old["kind"] != new["kind"]:
        breaking.append(f"{where}: kind {old['kind']} -> {new['kind']}")
        return
    for key, before in old.items():
        after = new.get(key)
        if key in ("kind", "value"):
            continue  # the version is checked on its own, as PLUGIN_API_VERSION
        if key in ("signature", "init"):
            if not _only_grew_optionally(before, after):
                breaking.append(f"{where}: {key} {before} -> {after}")
            elif after != before:
                additive.append(f"{where}: {key} gained {after[len(before):]}")
            continue
        breaking.extend(
            f"{where}: {key} lost {item}" for item in before if item not in after
        )
        additive.extend(
            f"{where}: {key} gained {item}" for item in after if item not in before
        )


def _only_grew_optionally(before: list[str], after: list[str]) -> bool:
    """Whether *after* is *before* plus trailing parameters a caller may omit."""
    if after[: len(before)] != before:
        return False
    return all(row.endswith(":1") or ":VAR_" in row for row in after[len(before) :])


def check_version_bump(old: dict, new: dict) -> list[str]:
    """Why *new* may not replace *old* as the snapshot, or `[]` when it may."""
    breaking, additive = classify_changes(old, new)
    old_version, new_version = tuple(old["plugin_api_version"]), tuple(
        new["plugin_api_version"]
    )
    if breaking and new_version[0] <= old_version[0]:
        return [
            f"A breaking change to the plugin API needs a new major in "
            f"PLUGIN_API_VERSION (now {new_version[0]}.{new_version[1]}, the "
            f"snapshot has {old_version[0]}.{old_version[1]}): deprecate the "
            f"name for a release first (`_DEPRECATED` in the facade), then "
            f"bump the major. Breaking: {breaking}"
        ]
    if additive and not breaking and new_version <= old_version:
        return [
            f"A new name or member in the plugin API needs a new minor in "
            f"PLUGIN_API_VERSION (now {new_version[0]}.{new_version[1]}, the "
            f"snapshot has {old_version[0]}.{old_version[1]}). Added: {additive}"
        ]
    return []


@pytest.fixture(scope="module")
def snapshot() -> dict:
    """Load the golden file, regenerating it first when explicitly requested."""
    current = build_surface()
    if os.environ.get("UPDATE_API_SNAPSHOT"):
        if SNAPSHOT_PATH.exists():
            problems = check_version_bump(
                json.loads(SNAPSHOT_PATH.read_text()), current
            )
            assert not problems, "\n".join(problems)
        SNAPSHOT_PATH.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
    assert SNAPSHOT_PATH.exists(), (
        f"{SNAPSHOT_PATH} is missing. Generate it with "
        "UPDATE_API_SNAPSHOT=1 pytest test/test_plugin_api_contract.py"
    )
    return json.loads(SNAPSHOT_PATH.read_text())


def test_the_plugin_api_matches_the_recorded_snapshot(snapshot):
    current = build_surface()
    problems = check_version_bump(snapshot, current)
    breaking, additive = classify_changes(snapshot, current)
    assert not problems, "\n".join(problems)
    assert not (breaking or additive), (
        "The plugin API drifted from test/plugin_api_snapshot.json "
        f"(version {current['plugin_api_version']}). Review the change and "
        "regenerate with UPDATE_API_SNAPSHOT=1.\n" + "\n".join([*breaking, *additive])
    )


def test_the_api_version_is_the_recorded_one(snapshot):
    assert list(zrb.plugin.PLUGIN_API_VERSION) == snapshot["plugin_api_version"], (
        "PLUGIN_API_VERSION changed: bump it together with the snapshot "
        "(UPDATE_API_SNAPSHOT=1), so the version a plugin checks is the one "
        "the recorded surface belongs to."
    )


def _surface(names: dict[str, dict], version=(1, 0)) -> dict:
    return {
        "plugin_api_version": list(version),
        "modules": {"zrb.plugin": {"__all__": sorted(names), "names": names}},
    }


_FUNCTION = {"kind": "function", "signature": ["x:POSITIONAL_OR_KEYWORD:0"]}


def test_removing_a_name_without_a_major_bump_names_the_name_and_the_fix():
    old = _surface({"keep": _FUNCTION, "gone": _FUNCTION})
    new = _surface({"keep": _FUNCTION})

    problems = check_version_bump(old, new)

    assert len(problems) == 1
    assert "new major" in problems[0]
    assert "zrb.plugin.gone: removed" in problems[0]


def test_removing_a_name_with_a_major_bump_is_allowed():
    old = _surface({"keep": _FUNCTION, "gone": _FUNCTION})
    new = _surface({"keep": _FUNCTION}, version=(2, 0))

    assert check_version_bump(old, new) == []


def test_changing_a_signature_is_breaking_and_dropping_a_member_too():
    old = _surface({"f": _FUNCTION})
    renamed = _surface(
        {"f": {"kind": "function", "signature": ["y:POSITIONAL_OR_KEYWORD:0"]}}
    )

    assert classify_changes(old, renamed)[0]
    assert check_version_bump(old, renamed)


def test_adding_a_name_needs_a_minor_bump_only():
    old = _surface({"keep": _FUNCTION})
    added = _surface({"keep": _FUNCTION, "new": _FUNCTION})
    bumped = _surface({"keep": _FUNCTION, "new": _FUNCTION}, version=(1, 1))

    unbumped_problems = check_version_bump(old, added)

    assert len(unbumped_problems) == 1 and "new minor" in unbumped_problems[0]
    assert check_version_bump(old, bumped) == []


def test_an_optional_trailing_parameter_is_additive_and_a_required_one_breaking():
    old = _surface({"f": _FUNCTION})
    optional = {
        "kind": "function",
        "signature": [*_FUNCTION["signature"], "y:KEYWORD_ONLY:1"],
    }
    required = {
        "kind": "function",
        "signature": [*_FUNCTION["signature"], "y:KEYWORD_ONLY:0"],
    }
    reordered = {
        "kind": "function",
        "signature": ["y:KEYWORD_ONLY:1", *_FUNCTION["signature"]],
    }

    assert classify_changes(old, _surface({"f": optional})) == (
        [],
        ["zrb.plugin.f: signature gained ['y:KEYWORD_ONLY:1']"],
    )
    assert classify_changes(old, _surface({"f": required}))[0]
    assert classify_changes(old, _surface({"f": reordered}))[0]


def test_a_class_losing_a_member_or_a_kind_is_breaking():
    old = _surface({"C": {"kind": "enum", "members": ["A", "B"]}})

    lost = classify_changes(old, _surface({"C": {"kind": "enum", "members": ["A"]}}))
    morphed = classify_changes(old, _surface({"C": {"kind": "class", "members": []}}))

    assert lost[0] == ["zrb.plugin.C: members lost B"]
    assert morphed[0] == ["zrb.plugin.C: kind enum -> class"]


def test_a_vanished_module_is_breaking_and_a_new_one_additive():
    old = {"plugin_api_version": [1, 0], "modules": {"a": {"names": {"x": _FUNCTION}}}}
    new = {"plugin_api_version": [1, 0], "modules": {"b": {"names": {}}}}

    assert classify_changes(old, new) == (["a.x: removed"], ["b: new module"])


def test_every_kind_of_export_is_described():
    class Plain:
        def method(self, a, b=1):
            """Doc."""

    @dataclasses.dataclass
    class Data:
        a: int
        b: int = 0

    class Color(enum.Enum):
        RED = 1

    class Spec(typing.TypedDict):
        key: str

    async def coro(x):
        return x

    assert describe_export(Plain) == {"kind": "class", "init": [], "members": []}
    assert describe_export(Data)["fields"] == ["a:0", "b:1"]
    assert describe_export(Color) == {"kind": "enum", "members": ["RED"]}
    assert describe_export(Spec)["keys"] == ["key"]
    assert describe_export(coro)["kind"] == "coroutine function"
    assert describe_export((1, 0)) == {"kind": "tuple", "value": [1, 0]}
    assert describe_export(object())["kind"] == "instance of object"
