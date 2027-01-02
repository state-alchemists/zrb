"""Every chat task has an interactive runner, and the session UI is not loaded for it.

The runner is registered by the module `task/chat/running.py` imports, not by the
`llm chat` command, so a chat task a `zrb_init.py` declares, or one used as a
library, finds one. It must do so without loading the session UI.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from zrb.llm.contracts.shared import session_presentation
from zrb.llm.presentation.ui import session as ui_session
from zrb.llm.presentation.ui.fallback.interactive_runner import (
    run_interactive_session_on_demand,
)

SRC = Path(__file__).parents[5] / "src"
UI_SESSION = "zrb.llm.presentation.ui.session"

# What a bare interpreter needs from the parent; see `test_facade_import_cost.py`.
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


def _probe_in_clean_interpreter(code: str) -> dict:
    """Run *code* in a fresh interpreter that imports this checkout.

    The process-wide runner is shared state: the chat tests register it and clear
    it, so only a fresh interpreter shows what loading a chat task does on its own.
    """
    env = {"PYTHONPATH": str(SRC), "HOME": str(Path.home())}
    env.update({name: os.environ[name] for name in _INHERITED if name in os.environ})
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, f"the probe failed: {result.stderr[-2000:]}"
    return json.loads(result.stdout.strip().splitlines()[-1])


_REPORT = (
    "from zrb.llm.contracts.shared.session_presentation import get_interactive_runner\n"
    "LLMChatTask(name='mine', message='hi')\n"
    "print(json.dumps({'has_runner': get_interactive_runner() is not None,\n"
    f"  'ui_loaded': '{UI_SESSION}' in sys.modules,\n"
    "  'chat_module_loaded': 'zrb.builtin.llm.chat' in sys.modules,\n"
    "  'builtin_loaded': 'zrb.builtin' in sys.modules}))"
)


def test_a_chat_task_has_a_runner_without_the_chat_command_or_the_ui():
    """A library import: no `zrb.builtin`, no `llm chat`, and still a runner."""
    found = _probe_in_clean_interpreter(
        "import json, sys\n"
        "from zrb.llm.orchestration.task.chat.task import LLMChatTask\n" + _REPORT
    )

    assert found["has_runner"], "a chat task has no interactive runner"
    assert not found["builtin_loaded"], "the probe was meant to skip `zrb.builtin`"
    assert not found["chat_module_loaded"], "the runner must not need `llm chat`"
    assert not found["ui_loaded"], "registering the runner loaded the session UI"


def test_a_chat_task_a_zrb_init_declares_has_a_runner_too():
    """The CLI case: `zrb.builtin` is loaded, the task is the user's own."""
    found = _probe_in_clean_interpreter(
        "import json, sys\n"
        "import zrb.builtin\n"
        "from zrb import LLMChatTask\n" + _REPORT
    )

    assert found["has_runner"], "a custom chat task has no interactive runner"
    assert not found["chat_module_loaded"], "the runner must not need `llm chat`"
    assert not found["ui_loaded"], "registering the runner loaded the session UI"


@pytest.mark.asyncio
async def test_the_stand_in_hands_the_session_to_the_real_runner(monkeypatch):
    received = {}

    async def real_runner(task, **session_args):
        received.update(task=task, **session_args)
        return "ui-ran"

    monkeypatch.setattr(ui_session, "run_interactive_session", real_runner)
    task = object()

    result = await run_interactive_session_on_demand(
        task, ctx="ctx", initial_message="hello"  # type: ignore[arg-type]
    )

    assert result == "ui-ran"
    assert received == {"task": task, "ctx": "ctx", "initial_message": "hello"}


def test_a_runner_the_application_registered_first_survives_loading_a_chat_task():
    """Import order must not decide which runner a session uses."""
    found = _probe_in_clean_interpreter(
        "import json\n"
        "from zrb.llm.contracts.shared.session_presentation import (\n"
        "    get_interactive_runner, register_interactive_runner)\n"
        "async def custom_runner(task, **session_args): return 'custom'\n"
        "register_interactive_runner(custom_runner)\n"
        "from zrb import LLMChatTask\n"
        "LLMChatTask(name='mine', message='hi')\n"
        "print(json.dumps({'kept': get_interactive_runner() is custom_runner}))"
    )

    assert found["kept"], "loading a chat task replaced the application's own runner"


def test_a_runner_registered_after_a_chat_task_loads_replaces_the_default():
    found = _probe_in_clean_interpreter(
        "import json\n"
        "from zrb import LLMChatTask\n"
        "LLMChatTask(name='mine', message='hi')\n"
        "from zrb.llm.contracts.shared.session_presentation import (\n"
        "    get_interactive_runner, register_interactive_runner)\n"
        "async def custom_runner(task, **session_args): return 'custom'\n"
        "register_interactive_runner(custom_runner)\n"
        "print(json.dumps({'wins': get_interactive_runner() is custom_runner}))"
    )

    assert found["wins"], "an explicit registration lost to the default"


async def _runner(*args, **kwargs):
    return "runner"


def test_a_default_runner_fills_an_empty_seam(monkeypatch):
    monkeypatch.setattr(session_presentation, "_runner", None)

    session_presentation.register_default_interactive_runner(_runner)

    assert session_presentation.get_interactive_runner() is _runner


def test_a_default_runner_keeps_the_one_already_registered(monkeypatch):
    async def chosen(*args, **kwargs):
        return "chosen"

    monkeypatch.setattr(session_presentation, "_runner", chosen)

    session_presentation.register_default_interactive_runner(_runner)

    assert session_presentation.get_interactive_runner() is chosen
