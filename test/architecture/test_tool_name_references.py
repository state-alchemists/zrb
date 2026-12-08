"""Guards against a message telling the model to call a tool that does not exist.

A message that says "use List to see what exists" reads perfectly and is
unfollowable: the tool is registered as `LS`, and the model spends a round
finding that out. The class is wider than one name — `Bash` is Claude's name for
`Shell`, and plan mode once named `ExitPlanMode` while that tool sat behind
`search_tools`. Every one of those is a sentence no test read.

The truth here is the name a tool is registered under, which zrb sets with
`some_tool.__name__ = "Name"`. A name written there and nowhere else is still a
real tool: the browser and worktree tools register conditionally, so what this
test asks is "does a tool by this name exist in the tree", not "is it on in
this configuration".

`NON_TOOL_NAMES` is for a capitalised word that follows "use" or "call" without
naming a tool — a format, a scheme, a UI class, a family prefix.
"""

import ast
import re
from pathlib import Path

SRC = Path(__file__).parents[2] / "src" / "zrb"
SCANNED = (SRC / "llm",)

#: Capitalised words that follow "use" or "call" and name no tool.
NON_TOOL_NAMES: dict[str, str] = {
    "LSP": "a tool family: the tools are LspFindDefinition and its siblings",
    "Markdown": "a document format, in a prompt that extracts it",
    "MultiUI": "a UI class a task is told to use",
    "URL": "a scheme a builtin's docstring mentions",
}

#: "use Read", "Use Grep", "call ExitPlanMode" — the shape that goes stale.
_INSTRUCTION = re.compile(r"\b(?:use|Use|call|Call) ([A-Z][A-Za-z0-9]+)\b")

#: `list_files.__name__ = "LS"` — how a tool states the name a model sees.
_NAME_ASSIGNMENT = re.compile(r'__name__ = "([A-Za-z][A-Za-z0-9]*)"')


def _registered_names() -> set[str]:
    """Every name a tool is registered under, from the assignment that sets it."""
    names: set[str] = set()
    for path in sorted(SRC.rglob("*.py")):
        names.update(_NAME_ASSIGNMENT.findall(path.read_text(encoding="utf-8")))
    return names


def _texts(path: Path):
    """*path*'s string literals, as (line, text) — comments and code excluded."""
    if path.suffix == ".md":
        yield 0, path.read_text(encoding="utf-8")
        return
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
            continue
        if isinstance(node, ast.JoinedStr):
            yield node.lineno, "".join(
                str(value.value) if isinstance(value, ast.Constant) else ""
                for value in node.values
            )


def test_every_tool_a_message_says_to_use_is_registered():
    registered = _registered_names()
    stale = []
    for root in SCANNED:
        for path in sorted(root.rglob("*")):
            if path.suffix not in (".py", ".md"):
                continue
            for lineno, text in _texts(path):
                for name in _INSTRUCTION.findall(text):
                    if name in registered or name in NON_TOOL_NAMES:
                        continue
                    where = path.relative_to(SRC).as_posix()
                    stale.append(
                        f"{where}{':' + str(lineno) if lineno else ''}: {name}"
                    )
    assert not stale, (
        "Message(s) naming a tool that is not registered — the tool was renamed, "
        "or the word names no tool and belongs in NON_TOOL_NAMES:\n" + "\n".join(stale)
    )
