"""Every module opens with a docstring.

A reader arriving at a module learns its job from its first lines or from its
body. The sweep that closed 4.14.0 wrote docstrings for 273 modules and missed
one, because nothing checked: this file is the check, so the release note's
claim cannot quietly stop being true.

One to four lines is enough — what the module owns and, where its package has
siblings, which job belongs elsewhere.
"""

import ast
import pathlib

REPO_ROOT = pathlib.Path(__file__).parents[2]
SRC = REPO_ROOT / "src" / "zrb"


def _module_docstring(path: pathlib.Path) -> str:
    """The module's leading docstring, or an empty string when it has none."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if not tree.body:
        return ""
    first = tree.body[0]
    if not isinstance(first, ast.Expr):
        return ""
    if not isinstance(first.value, ast.Constant):
        return ""
    if not isinstance(first.value.value, str):
        return ""
    return first.value.value


def test_a_module_that_opens_with_an_import_has_no_docstring(tmp_path):
    bare = tmp_path / "bare.py"
    bare.write_text("import ast\n", encoding="utf-8")
    documented = tmp_path / "documented.py"
    documented.write_text('"""What it owns."""\n\nimport ast\n', encoding="utf-8")

    assert _module_docstring(bare) == ""
    assert _module_docstring(documented) == "What it owns."


def test_every_module_under_src_opens_with_a_docstring():
    missing = sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for path in SRC.rglob("*.py")
        if not _module_docstring(path).strip()
    )

    assert not missing, (
        "Modules that open straight into their imports, so a reader learns "
        "their job only by reading the body. Write one to four lines saying "
        f"what each owns: {missing}"
    )
