"""Golden-file contract for the `zrb.*` public API surface.

This is the regression net for refactors that reshape public signatures
(constructor grouping, parameter collapse, method extraction). It pins three
things per exported name:

  * membership of ``zrb.__all__``
  * every public method/property on each exported class
  * every ``__init__`` parameter that zrb itself defines: name, order, kind,
    and *whether* it has a default

How each is described (and why defaults are booleans, and which inherited
``__init__`` is skipped) is in ``api_surface.py``, shared with the plugin API
contract (``test_plugin_api_contract.py``).

To accept an intentional change, review the diff and regenerate:

    UPDATE_API_SNAPSHOT=1 pytest test/test_public_api_contract.py
"""

import inspect
import json
import os
import pathlib

import pytest
from api_surface import class_init_of, public_members, render_drift, signature_of

import zrb

SNAPSHOT_PATH = pathlib.Path(__file__).parent / "public_api_snapshot.json"


def build_surface() -> dict:
    """Snapshot the whole exported API surface as plain, diffable JSON."""
    surface = {"__all__": sorted(zrb.__all__), "classes": {}, "functions": {}}
    for name in sorted(zrb.__all__):
        obj = getattr(zrb, name, None)
        if inspect.isclass(obj):
            surface["classes"][name] = {
                "init": class_init_of(obj),
                "members": public_members(obj),
            }
        elif inspect.isfunction(obj):
            surface["functions"][name] = signature_of(obj)
    return surface


@pytest.fixture(scope="module")
def snapshot() -> dict:
    """Load the golden file, regenerating it first when explicitly requested."""
    current = build_surface()
    if os.environ.get("UPDATE_API_SNAPSHOT"):
        SNAPSHOT_PATH.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
    assert SNAPSHOT_PATH.exists(), (
        f"{SNAPSHOT_PATH} is missing. Generate it with "
        "UPDATE_API_SNAPSHOT=1 pytest test/test_public_api_contract.py"
    )
    return json.loads(SNAPSHOT_PATH.read_text())


def test_exported_names_are_unchanged(snapshot):
    current = build_surface()["__all__"]
    assert current == snapshot["__all__"], (
        "zrb.__all__ changed. Removing an export breaks user code; adding one is "
        "fine but must be recorded via UPDATE_API_SNAPSHOT=1."
    )


def test_exported_class_constructors_are_unchanged(snapshot):
    current = build_surface()["classes"]
    drifted = {
        name: (snapshot["classes"][name]["init"], spec["init"])
        for name, spec in current.items()
        if name in snapshot["classes"]
        and spec["init"] != snapshot["classes"][name]["init"]
    }
    assert not drifted, render_drift(drifted, "constructor parameters")


def test_exported_class_members_are_unchanged(snapshot):
    current = build_surface()["classes"]
    drifted = {
        name: (snapshot["classes"][name]["members"], spec["members"])
        for name, spec in current.items()
        if name in snapshot["classes"]
        and spec["members"] != snapshot["classes"][name]["members"]
    }
    assert not drifted, render_drift(drifted, "members")


def test_exported_functions_are_unchanged(snapshot):
    current = build_surface()["functions"]
    drifted = {
        name: (snapshot["functions"][name], spec)
        for name, spec in current.items()
        if name in snapshot["functions"] and spec != snapshot["functions"][name]
    }
    assert not drifted, render_drift(drifted, "function parameters")


def test_lazily_exported_names_behave_like_eager_ones():
    """A PEP-562 export must be indistinguishable from a normal one.

    `zrb.User` is resolved through `zrb.__getattr__` so that importing its
    module — which declares a pydantic model, and so loads pydantic's schema
    machinery — stays off the `import zrb` path. Every way a caller can reach
    a normal export must keep working, `dir()` included: defining
    `__getattr__` without `__dir__` silently drops the name from `dir(zrb)`
    and from REPL/IDE completion while `import` still succeeds, which is
    exactly the kind of breakage a signature snapshot cannot see.
    """
    import zrb

    # Named by their public names, not read off the module's private table:
    # a test that asks the implementation what it exports cannot catch the
    # implementation dropping one.
    lazy = {"User"}
    for name in lazy:
        assert name in zrb.__all__, f"{name} vanished from __all__"
        assert name in dir(zrb), f"{name} is not in dir(zrb) — add it to __dir__"
        assert getattr(zrb, name) is getattr(zrb, name), f"{name} is not stable"

    namespace: dict = {}
    exec("from zrb import *", namespace)  # noqa: S102 - exercising the real path
    assert lazy <= set(namespace), "star-import lost a lazily exported name"


def test_every_exported_name_actually_resolves():
    """`__all__` must not promise a name that no longer resolves."""
    import zrb

    missing = [name for name in zrb.__all__ if not hasattr(zrb, name)]
    assert not missing, f"__all__ promises unresolvable name(s): {missing}"


def test_unknown_attribute_still_raises_attribute_error():
    """`__getattr__` must not swallow typos into something truthy."""
    import zrb

    try:
        zrb.DefinitelyNotAnExport
    except AttributeError:
        return
    raise AssertionError("a bogus attribute did not raise AttributeError")


@pytest.mark.parametrize("name", ["LLMConfig", "llm_config", "UICommands", "fstring"])
def test_a_retired_export_fails_with_what_to_use_instead(name):
    with pytest.raises(ImportError, match="removed in 3.0.0") as excinfo:
        exec(f"from zrb import {name}", {})
    assert "docs/operations/upgrading.md" in str(excinfo.value)
    assert not isinstance(excinfo.value, AttributeError)
