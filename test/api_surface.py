"""Helpers that describe an exported API surface as stable, diffable JSON.

Shared by the two contract tests that pin an export list against a golden file:
`test_public_api_contract.py` (`zrb.*`) and `test_plugin_api_contract.py`
(`zrb.plugin.*`). Each pins what a caller can break on: the membership of
`__all__`, the public members of every exported class, and every parameter zrb
itself defines, by name, order, kind and *whether* it has a default.

`__init__` inherited from a non-zrb base (`enum.Enum`, a pydantic model, a
`typing.Protocol`) is not pinned: its signature is upstream-controlled and can
shift across Python versions (CPython renamed Enum's `**kwargs` to `**kwds` in
3.13), which would make a snapshot unstable for no zrb change.

Defaults are recorded as a boolean, never by value. Several defaults are live
singletons (`hook_manager`) whose `repr` carries a memory address, so pinning
values would make a snapshot unstable across runs. The boolean still catches
what matters: a parameter dropped, renamed, reordered, or turned from optional
into required.
"""

import inspect


def signature_of(func: object) -> list[str]:
    """Describe a callable's parameters as stable `name:kind:has_default` rows."""
    try:
        signature = inspect.signature(func)  # type: ignore[arg-type]
    except (TypeError, ValueError):  # pragma: no cover - builtins without signature
        return []
    rows = []
    for name, param in signature.parameters.items():
        if name == "self":
            continue
        has_default = param.default is not inspect.Parameter.empty
        rows.append(f"{name}:{param.kind.name}:{int(has_default)}")
    return rows


def class_init_of(cls: type) -> list[str]:
    """Describe `__init__` parameters only when zrb defines the constructor.

    `cls.__init__` may be inherited from a non-zrb base, whose signature is
    controlled upstream. That signature is not zrb's public contract, so it is
    not pinned, mirroring the zrb-ownership filter `public_members` applies.
    """
    module = getattr(cls.__init__, "__module__", None)
    if not module or not module.startswith("zrb"):
        return []
    return signature_of(cls.__init__)


def public_members(cls: type) -> list[str]:
    """List public methods and properties that `cls` defines or inherits from zrb."""
    names = []
    for name, member in inspect.getmembers(
        cls, lambda x: inspect.isfunction(x) or isinstance(x, property)
    ):
        if name.startswith("_"):
            continue
        target = member.fget if isinstance(member, property) else member
        module = getattr(target, "__module__", None)
        if not module or not module.startswith("zrb"):
            continue
        names.append(name)
    return sorted(names)


def render_drift(drifted: dict, subject: str) -> str:
    """Render a removed/added diff per drifted name, so failures name the culprit."""
    lines = [f"Public {subject} drifted from the recorded snapshot:"]
    for name, (expected, actual) in sorted(drifted.items()):
        removed = [item for item in expected if item not in actual]
        added = [item for item in actual if item not in expected]
        lines.append(f"  {name}:")
        if removed:
            lines.append(f"    removed: {removed}")
        if added:
            lines.append(f"    added:   {added}")
        if not removed and not added:
            lines.append(f"    reordered: {expected} -> {actual}")
    lines.append(
        "Removals and reorderings break user code. If the change is intended, "
        "regenerate with UPDATE_API_SNAPSHOT=1."
    )
    return "\n".join(lines)
