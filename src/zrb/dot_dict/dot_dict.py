"""A dict whose keys can also be read and written as attributes.

Nothing is validated on the way in: `ctx.input.name` works because the key is
there, not because anything checked it. `copy` returns a `DotDict`, so a copy
stays dotted."""

from typing import Any


class DotDict(dict[str, Any]):
    def __getattr__(self, key: str) -> Any:
        try:
            return self[key]
        except KeyError:
            raise AttributeError(f"'DotDict' object has no attribute '{key}'") from None

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value

    def __delattr__(self, key: str) -> None:
        try:
            del self[key]
        except KeyError:
            raise AttributeError(f"'DotDict' object has no attribute '{key}'") from None

    def copy(self) -> "DotDict":
        return DotDict(super().copy())
