"""Nothing under `src/zrb` depends on `zrb.plugin`.

`zrb.plugin` is a promise made to code outside this repository: a facade over
zrb's internals, frozen by a snapshot. If zrb itself imported it, an internal
refactor would have to keep the facade's shape to stay working, and the facade
would stop being a layer plugins sit on and become one the core sits on. The
direction is one-way: a plugin imports `zrb.plugin`, `zrb.plugin` imports zrb.

The only files allowed to name it are the package's own modules.
"""

import ast
from pathlib import Path

SRC = Path(__file__).parents[2] / "src" / "zrb"
PLUGIN_PACKAGE = SRC / "plugin"


def _imports_plugin_api(path: Path) -> list[str]:
    """The `zrb.plugin` imports in *path*, at any depth, as written."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            if node.module == "zrb.plugin" or (node.module or "").startswith(
                "zrb.plugin."
            ):
                found.append(f"from {node.module} import ...")
            elif node.module == "zrb" and any(
                alias.name == "plugin" for alias in node.names
            ):
                found.append("from zrb import plugin")
        elif isinstance(node, ast.Import):
            found.extend(
                f"import {alias.name}"
                for alias in node.names
                if alias.name == "zrb.plugin" or alias.name.startswith("zrb.plugin.")
            )
    return found


def test_the_detector_sees_every_way_to_import_the_package(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text(
        "import zrb.plugin\n"
        "import zrb.plugin.ui as ui\n"
        "from zrb.plugin import CFG\n"
        "from zrb.plugin.media import is_speaking\n"
        "from zrb import plugin\n"
        "def f():\n    from zrb.plugin.chat import on_chat\n",
        encoding="utf-8",
    )

    assert len(_imports_plugin_api(source)) == 6


def test_the_detector_ignores_unrelated_imports(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text(
        "import zrb\nfrom zrb import CFG\nfrom zrb.llm_plugin import x\n"
        "from zrb.pluginish import y\n",
        encoding="utf-8",
    )

    assert _imports_plugin_api(source) == []


def test_nothing_under_src_imports_the_plugin_api():
    offenders = {
        path.relative_to(SRC).as_posix(): imports
        for path in sorted(SRC.rglob("*.py"))
        if PLUGIN_PACKAGE not in path.parents
        for imports in [_imports_plugin_api(path)]
        if imports
    }

    assert not offenders, (
        "These modules import `zrb.plugin`, the outbound-only plugin API: "
        f"{offenders}. Import the internal module it re-exports instead; a "
        "facade promised to plugins must not be something the core depends on."
    )
