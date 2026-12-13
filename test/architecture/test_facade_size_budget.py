"""Fitness function for facade-file growth.

Extracting a part is meant to shrink its owner's facade, and does not when
the property getters, setters and delegators pointing at the part stay
behind — logic moves out, boilerplate doesn't, and the file keeps its size.

A facade legitimately grows as its owner gains genuine new public surface.
That growth is a decision, so it is not absorbed silently: every count below
is the file's exact size, and any diff that changes one says so.

The module docstring is not surface. What this file weighs is the code a
reader has to get past to reach the facade — the delegators, the properties,
the setters — so the leading docstring and the blank line after it are
excluded. Documentation explains the file; it must never be paid for out of
the budget that exists to keep the boilerplate out.
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]
SRC = REPO_ROOT / "src" / "zrb"

# Path relative to src/zrb -> the file's code size, its module docstring and
# the blank line after it excluded. Ceilings that only ever go DOWN: lowering
# one needs nothing but the diff that earns it, and raising one needs an ADR
# saying why the surface genuinely grew — not a comment on the line. Pinned
# exactly, with no headroom, because slack silently absorbs the next few
# additions, which is the drift this file exists to make visible.
FACADE_BUDGETS = {
    "llm/presentation/ui/base/ui.py": 1161,
    "llm/presentation/ui/default/ui.py": 819,
    "llm/orchestration/task/chat/task.py": 1036,
    "llm/orchestration/task/llm_task.py": 813,
    "llm/orchestration/subagent/manager/manager.py": 143,
}


def _surface_size(path: Path) -> int:
    """The line count without the module docstring and the blank after it."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    tree = ast.parse(text)
    if not tree.body:
        return len(lines)
    first = tree.body[0]
    if not (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        return len(lines)
    end = first.end_lineno
    if end is None:
        return len(lines)
    separator = 1 if end < len(lines) and lines[end].strip() == "" else 0
    return len(lines) - end - separator


def test_a_module_docstring_is_not_facade_size(tmp_path):
    """Documentation added above a facade leaves its pin where it was."""
    body = "from pathlib import Path\n\n\nclass Facade:\n    pass\n"
    without = tmp_path / "without.py"
    without.write_text(body, encoding="utf-8")
    with_docstring = tmp_path / "with_docstring.py"
    with_docstring.write_text('"""One line."""\n\n' + body, encoding="utf-8")
    with_bare_docstring = tmp_path / "with_bare_docstring.py"
    with_bare_docstring.write_text('"""One line."""\n' + body, encoding="utf-8")

    assert _surface_size(without) == 5
    assert _surface_size(with_docstring) == 5
    assert _surface_size(with_bare_docstring) == 5


def test_every_facade_is_exactly_its_pinned_size():
    """A facade that moved states its new size in the same diff.

    Equality rather than a ceiling: a ceiling can only notice that a file grew
    past it, so a budget that was raised to fit the growth is invisible to it.
    """
    drifted = {}
    for rel_path, budget in FACADE_BUDGETS.items():
        actual = _surface_size(SRC / rel_path)
        if actual != budget:
            drifted[rel_path] = (actual, budget)
    assert not drifted, (
        "Facade file(s) no longer match their pinned size — (actual, pinned). "
        "Over the pin: the growth is either real new surface, which needs an "
        "ADR and then the new number here, or the delegators and properties "
        "that should have moved into the part its logic went to. Under it: "
        "lower the number in this same diff, so the reclaimed lines cannot "
        f"grow back for free: {drifted}"
    )
