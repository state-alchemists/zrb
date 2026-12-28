"""Every built-in tool argument that names a thing is read by the cue hook.

`memory-cue` recalls a stored claim when a tool call touches the name it was
stored under, and it reads the call's naming arguments to find that name. Leaving
one out is a silent miss: `SearchFiles` selects files with `file_pattern`, and for
a while the hook did not read it. A review caught that one by hand; this walks the
exposed tools' own signatures instead, so the next naming argument fails here.
"""

from __future__ import annotations

import ast
from pathlib import Path

from zrb.llm.capabilities.hook.builtin.memory_cue import NAME_ARG_KEYS

REPO_ROOT = Path(__file__).parents[2]
TOOLS = REPO_ROOT / "src" / "zrb" / "llm" / "capabilities" / "tool"

# What makes a function an exposed tool rather than a helper beside it.
TOOL_DECORATORS = frozenset({"requires_purpose", "tool_safe_async"})

# The words a tool writer already uses for the thing a call touches. A parameter
# named after one of them names something, and the hook has to read it.
NAMING_WORDS = (
    "path",
    "file",
    "dir",
    "folder",
    "pattern",
    "glob",
    "url",
    "uri",
    "cwd",
    "root",
)

# Names that say nothing about a file and still name a thing on both ends of it.
NAMING_NAMES = frozenset({"src", "dst"})


def _holds_text(annotation: ast.expr | None) -> bool:
    """Whether the parameter holds text; `files_only: bool` only reads like a path."""
    if annotation is None:
        return False
    rendered = ast.unparse(annotation)
    return (
        rendered == "str"
        or rendered.startswith("Annotated[str")
        or rendered.startswith("str |")
        or rendered.startswith("Optional[str]")
    )


def _naming_arguments() -> tuple[list[tuple[str, str, str]], int]:
    """Every naming text argument of an exposed tool, and the tool count walked."""
    found: list[tuple[str, str, str]] = []
    tools = 0
    for path in sorted(TOOLS.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            decorators = {
                ast.unparse(item).split("(")[0].split(".")[-1]
                for item in node.decorator_list
            }
            if not decorators & TOOL_DECORATORS:
                continue
            tools += 1
            for argument in node.args.args + node.args.kwonlyargs:
                # `purpose` is the wrapper's own label for the call, not a name.
                if argument.arg == "purpose" or not _holds_text(argument.annotation):
                    continue
                lowered = argument.arg.lower()
                if lowered in NAMING_NAMES or any(
                    word in lowered for word in NAMING_WORDS
                ):
                    found.append((path.name, node.name, lowered))
    return found, tools


def test_the_walk_finds_the_tools_it_is_meant_to_read():
    """A guard that silently walked nothing would pass every time."""
    _found, tools = _naming_arguments()

    assert tools >= 20


def test_every_naming_argument_of_an_exposed_tool_is_read():
    found, _tools = _naming_arguments()
    unread = [
        f"{module}:{tool}({argument})"
        for module, tool, argument in found
        if argument not in NAME_ARG_KEYS
    ]

    assert unread == [], (
        "these tool arguments name a thing the call touches, and memory-cue does "
        "not read them: add each to NAME_ARG_KEYS, or say here why it is not a "
        "name: " + ", ".join(unread)
    )
