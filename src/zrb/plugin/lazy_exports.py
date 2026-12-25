"""The one resolver behind the three `zrb.plugin` facades.

`zrb.plugin`, `zrb.plugin.ui` and `zrb.plugin.media` each keep a name -> source
table and answer `__getattr__` with `resolve_export`, so importing a facade
loads no `zrb.llm` module and a name pays for its own source on first use.
The facades own the tables; this module owns how a table is read, cached and,
when a name is on its way out, warned about.
"""

import importlib
import sys
import warnings
from collections.abc import Mapping


def resolve_export(
    owner: str,
    table: Mapping[str, str],
    name: str,
    deprecated: Mapping[str, str] | None = None,
) -> object:
    """Import and return the export *name* of the facade module *owner*.

    A table value is a module path, or `module:attribute` when the facade names
    the object differently from where it is defined (`read_file_tool` is
    `read_file` in its module). The result is cached on the facade, so the
    second access is a plain attribute read and `vars(facade)` matches
    `dir(facade)`.

    A name in *deprecated* maps to the replacement a plugin should use. It keeps
    resolving until the next major API version, warns on every access (so it is
    never cached), and the warning points at the caller's line.

    Args:
        owner: The facade's `__name__`.
        table: Export name -> `module` or `module:attribute`.
        name: The attribute being read.
        deprecated: Export name -> the replacement named in the warning.

    Raises:
        AttributeError: *name* is not in *table*, as any module attribute miss.
    """
    target = table.get(name)
    if target is None:
        raise AttributeError(f"module {owner!r} has no attribute {name!r}")
    module_name, _, attribute = target.partition(":")
    value = getattr(importlib.import_module(module_name), attribute or name)
    replacement = (deprecated or {}).get(name)
    if replacement is not None:
        warnings.warn(
            f"{owner}.{name} is deprecated and will be removed in the next "
            f"major plugin API version; use {replacement} instead.",
            DeprecationWarning,
            stacklevel=3,
        )
        return value
    setattr(sys.modules[owner], name, value)
    return value
