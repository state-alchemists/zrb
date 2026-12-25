"""Two halves of one contract: the facade stays lazy, the CLI stays whole.

`zrb/__init__.py` resolves every export through PEP 562, so `import zrb` loads
no `zrb.*` submodule. That is what keeps a library import off the agent stack:
the eager facade spent ~0.53s of its ~0.56s inside the `zrb.builtin` tree,
because `llm_chat` pulls pydantic and pydantic-ai before anything runs.

The same deferral moves one side effect out of the package body: importing
`zrb.builtin` registers the built-in tasks on `cli`, and `zrb.__main__` is now
what does it. Both halves are pinned here, in a clean interpreter, because each
one fails silently on its own — an eager export costs every caller half a
second nobody attributes to zrb, and a lazy facade without the entry-point
import drops every built-in task from `zrb --help`, with exit code 0 and no
warning ("Invalid subcommand" only when the user tries one).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]
SRC = REPO_ROOT / "src"

# What a bare interpreter needs from the parent: PATH to start at all, plus the
# variables Windows requires to load its own runtime. zrb's import chain reaches
# `asyncio`, which imports `_overlapped` there and dies with `WinError 10106`
# without `SYSTEMROOT`. Names absent on this platform are skipped.
_INHERITED = (
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "COMSPEC",
    "PATHEXT",
    "PATH",
    "TEMP",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
)


def _run_in_clean_interpreter(
    code: str, *, home: Path | None = None, cwd: Path | None = None, **extra_env: str
) -> str:
    """Run *code* in a fresh interpreter that imports this tree, not an install.

    `PYTHONPATH` points at `src/` rather than relying on the editable install,
    so the interpreter under test is always the checkout this file is in. A
    probe that writes state (a chat session) passes its own *home* and *cwd*.
    """
    env = {"PYTHONPATH": str(SRC), "HOME": str(home or Path.home())}
    env.update({name: os.environ[name] for name in _INHERITED if name in os.environ})
    env.update(extra_env)
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=cwd or REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, f"the probe failed: {result.stderr[-2000:]}"
    return result.stdout


def _builtin_task_names() -> set[str]:
    """The task names `zrb.builtin` contributes, read in this process.

    Enumerated from `__all__` rather than from `cli.get_all_subtasks()`, so a
    task another test registered on the process-wide tree cannot widen it.
    """
    import zrb.builtin as builtin

    return {getattr(builtin, name).name for name in builtin.__all__}


def test_importing_zrb_loads_no_zrb_submodule():
    loaded = json.loads(
        _run_in_clean_interpreter(
            "import json, sys, zrb; "
            "print(json.dumps(sorted("
            "m for m in sys.modules if m == 'zrb' or m.startswith('zrb.'))))"
        )
    )
    assert loaded == ["zrb"], (
        "`import zrb` now loads zrb submodule(s) "
        f"{[name for name in loaded if name != 'zrb']}. Every caller pays for "
        "them, including one that wanted only `Task` and `make_task`. Keep the "
        "export lazy (a `_LAZY_EXPORTS` entry in `zrb/__init__.py`) or defer "
        "the import to the code that uses it."
    )


def test_the_entry_point_registers_every_builtin_task():
    expected = _builtin_task_names()
    registered = set(
        json.loads(
            _run_in_clean_interpreter(
                "import json; import zrb.__main__; "
                "from zrb.runner.cli import cli; "
                "print(json.dumps(sorted(task.name for task in cli.get_all_subtasks())))"
            )
        )
    )
    assert not expected - registered, (
        "The `zrb` entry point no longer registers every built-in task on "
        f"`cli`; missing: {sorted(expected - registered)}. `import zrb` is lazy "
        "and does not import `zrb.builtin` — `zrb/__main__.py` must, before "
        "`serve_cli` loads any init source."
    )


# `zrb llm chat` up to the point the screen is handed to the user: the real
# entry point, with the UI's run loop stubbed out once its module loads.
_CHAT_STARTUP_PROBE = """
import importlib.abc, importlib.util, json, os, sys

class _StopAtRunLoop(importlib.abc.MetaPathFinder):
    target = "zrb.llm.presentation.ui.default.ui"

    def find_spec(self, name, path, target=None):
        if name != self.target:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        load = spec.loader.exec_module

        def exec_module(module):
            load(module)

            async def run_async(ui):
                return "stopped"

            module.UI.run_async = run_async

        spec.loader.exec_module = exec_module
        return spec

sys.meta_path.insert(0, _StopAtRunLoop())
import zrb.__main__ as entry

sys.argv = ["zrb", "llm", "chat", "--interactive", "true"]
entry.serve_cli()
print(json.dumps(sorted(sys.modules)))
sys.exit(0)
"""

# Provider SDKs and the MCP client stack: each is paid only by the session
# that names that provider or configures an MCP server.
_NOT_LOADED_AT_CHAT_STARTUP = (
    "anthropic",
    "boto3",
    "cohere",
    "fastmcp",
    "google.genai",
    "groq",
    "mcp",
    "mistralai",
    "openai",
    "pydantic_ai.mcp",
    "pydantic_ai.models.anthropic",
    "pydantic_ai.models.bedrock",
    "pydantic_ai.models.cohere",
    "pydantic_ai.models.google",
    "pydantic_ai.models.groq",
    "pydantic_ai.models.mistral",
    "pydantic_ai.models.openai",
)


def test_chat_startup_loads_no_provider_sdk_for_an_openai_compatible_model(tmp_path):
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir()
    work.mkdir()
    output = _run_in_clean_interpreter(
        _CHAT_STARTUP_PROBE,
        home=home,
        cwd=work,
        ZRB_LLM_MODEL="openai:gpt-4o",
        OPENAI_API_KEY="not-a-real-key",
    )
    loaded = set(json.loads(output.strip().splitlines()[-1]))
    leaked = sorted(
        name
        for name in loaded
        for banned in _NOT_LOADED_AT_CHAT_STARTUP
        if name == banned or name.startswith(banned + ".")
    )
    assert not leaked, (
        "`zrb llm chat` now loads provider or MCP modules before the first "
        f"prompt: {leaked[:10]}. Each costs 0.3-1.5s and tens of MB for a "
        "session that never uses it. Resolve the model by name or by class "
        "module rather than by importing its class, and keep `MCPToolset` "
        "behind `zrb.llm.contracts.types.__getattr__`."
    )
