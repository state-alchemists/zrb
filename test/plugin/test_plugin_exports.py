"""Every `zrb.plugin` name resolves, stays lazy, and is the object zrb already has.

The three facades answer `__getattr__` from a table, so each way a caller can
reach a name has to keep working or a plugin breaks at import time on someone
else's machine: `from zrb.plugin import X`, attribute access, `dir()`, star
import. The facades also promise that importing them loads no `zrb.llm` module,
which is what lets a plugin check its API version before anything heavy loads.
"""

import json
import os
import subprocess
import sys
import types
import warnings
from pathlib import Path

import pytest

import zrb
import zrb.plugin
import zrb.plugin.media
import zrb.plugin.ui
from zrb.contextvars import current_chat_session_id
from zrb.plugin.lazy_exports import resolve_export
from zrb.util.contextvar_scope import scoped

REPO_ROOT = Path(__file__).parents[2]
SRC = REPO_ROOT / "src"
FACADES = [zrb.plugin, zrb.plugin.ui, zrb.plugin.media]

# The names `zrb.plugin` shares with the top-level `zrb`: the plugin API must
# hand out the very object an init script gets from `import zrb`.
SHARED_WITH_ZRB = {
    zrb.plugin: [
        "CFG",
        "AnyContext",
        "LLMChatTask",
        "HookContext",
        "HookEvent",
        "HookManager",
        "HookResult",
        "Skill",
        "skill_registry",
        "TriggerMessage",
        "TriggerReply",
        "model_resolver",
        "ModelResolver",
    ],
    zrb.plugin.ui: ["AnyUI"],
}

# What a bare interpreter needs from the parent; see
# `test/architecture/test_facade_import_cost.py` for why PATH-only is not enough.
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


def _loaded_after(code: str) -> list[str]:
    """Names of the modules a clean interpreter has loaded once *code* ran."""
    env = {"PYTHONPATH": str(SRC), "HOME": str(Path.home())}
    env.update({name: os.environ[name] for name in _INHERITED if name in os.environ})
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import json, sys; {code}; print(json.dumps(sorted(sys.modules)))",
        ],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, f"the probe failed: {result.stderr[-2000:]}"
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("facade", FACADES, ids=lambda module: module.__name__)
def test_every_exported_name_resolves_and_is_listed(facade):
    for name in facade.__all__:
        assert hasattr(facade, name), f"{facade.__name__}.{name} does not resolve"
        assert name in dir(facade), f"{name} is missing from dir({facade.__name__})"
        assert getattr(facade, name) is getattr(facade, name), f"{name} is unstable"


@pytest.mark.parametrize("facade", FACADES, ids=lambda module: module.__name__)
def test_star_import_brings_every_name(facade):
    namespace: dict = {}
    exec(f"from {facade.__name__} import *", namespace)  # noqa: S102

    assert set(facade.__all__) <= set(namespace)


@pytest.mark.parametrize("facade", FACADES, ids=lambda module: module.__name__)
def test_an_unknown_name_raises_attribute_error(facade):
    with pytest.raises(AttributeError, match="DefinitelyNotAnExport"):
        facade.DefinitelyNotAnExport


@pytest.mark.parametrize("facade", FACADES, ids=lambda module: module.__name__)
def test_every_all_entry_is_unique(facade):
    assert len(facade.__all__) == len(set(facade.__all__))


def test_a_name_shared_with_zrb_is_the_same_object():
    for facade, names in SHARED_WITH_ZRB.items():
        for name in names:
            assert getattr(facade, name) is getattr(zrb, name), (
                f"{facade.__name__}.{name} is not zrb.{name}: a plugin and an "
                "init script would hold two different objects"
            )


def test_the_core_names_come_from_where_zrb_defines_them():
    from zrb.llm.capabilities.tool import read_file, run_shell_command
    from zrb.llm.capabilities.tool_call import auto_approve

    assert zrb.plugin.read_file_tool is read_file
    assert zrb.plugin.run_shell_command_tool is run_shell_command
    assert zrb.plugin.auto_approve is auto_approve


def test_the_media_readers_answer_without_a_running_chat():
    # A session of its own: another test on this worker may leave dictation
    # registered for the shared CLI session.
    with scoped(current_chat_session_id, "plugin-media-reader-probe"):
        assert zrb.plugin.media.get_talk_command() == "/voice"
        assert zrb.plugin.media.get_remote_voice_url() is None
        assert zrb.plugin.media.get_listen_mode() == "off"


def test_the_talk_command_is_the_first_configured_one(monkeypatch):
    monkeypatch.setattr(zrb.CFG, "LLM_DICTATION_COMMANDS", ["/talk", "/t"])

    assert zrb.plugin.media.get_talk_command() == "/talk"


def test_the_talk_command_is_empty_when_none_is_configured(monkeypatch):
    monkeypatch.setenv(f"{zrb.CFG.ENV_PREFIX}_LLM_DICTATION_COMMANDS", ",")

    assert zrb.plugin.media.get_talk_command() == ""


def test_importing_the_facades_loads_no_llm_stack():
    loaded = _loaded_after(
        "import zrb.plugin, zrb.plugin.ui, zrb.plugin.media; "
        "zrb.plugin.require_plugin_api(1)"
    )

    heavy = [
        name
        for name in loaded
        if name.split(".")[0] in {"pydantic_ai", "pydantic", "prompt_toolkit"}
        or name.startswith("zrb.llm")
    ]
    assert not heavy, (
        "Importing a `zrb.plugin` facade now loads the LLM stack: "
        f"{heavy[:8]}. A plugin checks its API version first, on every start of "
        "every command; keep the export in the table instead of importing it, "
        "and import inside the wrapper function that needs it."
    )


def test_a_facade_loads_a_name_only_when_it_is_read():
    loaded = _loaded_after("import zrb.plugin.ui as ui; ui.StdUI")

    assert "zrb.llm.presentation.ui.fallback.std_ui" in loaded
    assert "zrb.llm.capabilities.approval" not in loaded


@pytest.fixture
def owner(monkeypatch):
    module = types.ModuleType("fake_plugin_owner")
    monkeypatch.setitem(sys.modules, "fake_plugin_owner", module)
    return module


def test_resolve_export_caches_the_value_on_the_owner(owner):
    table = {"Path": "pathlib", "joiner": "os.path:join"}

    assert resolve_export("fake_plugin_owner", table, "Path") is Path
    assert resolve_export("fake_plugin_owner", table, "joiner") is os.path.join
    assert owner.Path is Path and owner.joiner is os.path.join


def test_resolve_export_rejects_a_name_outside_the_table(owner):
    with pytest.raises(AttributeError, match="no attribute 'nope'"):
        resolve_export("fake_plugin_owner", {"Path": "pathlib"}, "nope")


def test_a_deprecated_export_warns_with_its_replacement_and_still_resolves(owner):
    table = {"Path": "pathlib"}
    deprecated = {"Path": "zrb.plugin.NewPath"}

    for _ in range(2):  # every access warns: a deprecated name is not cached
        with pytest.warns(
            DeprecationWarning, match=r"fake_plugin_owner\.Path.*zrb\.plugin\.NewPath"
        ):
            assert (
                resolve_export("fake_plugin_owner", table, "Path", deprecated) is Path
            )
    assert not hasattr(owner, "Path")


def test_a_name_that_is_not_deprecated_does_not_warn(owner):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        resolve_export("fake_plugin_owner", {"Path": "pathlib"}, "Path", {"Other": "x"})
