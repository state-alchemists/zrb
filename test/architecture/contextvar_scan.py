"""The `ContextVar`s under `src/zrb`, as the registry guards see them.

Two guards read the tree for them: `test_contextvar_registry_complete.py` holds
the index (every var is exported from `zrb.contextvars` or named as private) and
`test_contextvar_writes_are_scoped.py` holds the writes (every `.set()` is
paired with a reset). Both must agree on what a `ContextVar` definition is, so
that reading lives here once.

Nothing here asserts. The rules and their reasons are in the guard that applies
them.
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]
SRC = REPO_ROOT / "src" / "zrb"


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def relative(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


def _is_context_var_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "ContextVar"
    return isinstance(func, ast.Attribute) and func.attr == "ContextVar"


def definitions() -> dict[tuple[str, str], int]:
    """`(path relative to src/zrb, variable name)` -> line of every definition."""
    found: dict[tuple[str, str], int] = {}
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.Assign) and _is_context_var_call(node.value):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign) and _is_context_var_call(node.value):
                targets = [node.target]
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name):
                    found[(relative(path), target.id)] = node.lineno
    return found
