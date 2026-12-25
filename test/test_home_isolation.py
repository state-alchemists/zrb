"""No test may reach the developer's real zrb state: usage log, history, notes.

`~/.zrb/llm-usage` once held entries with model `test` and a tool named `echo`:
test runs had appended to the real usage log. The conftest redirects `HOME` and
the usage, history and snapshot directories before a test starts; these tests
fail the moment a store resolves outside that redirect, and the environment
restore never opens a window in which `HOME` is unset (an unset `HOME` makes
`~` expand to the real home through the password database).
"""

import importlib.util
import os
import sys
import tempfile
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from pydantic_ai.usage import RunUsage

from zrb.config.config import CFG
from zrb.llm.contracts.shared.usage_log import read_records, record_usage

REPO_ROOT = Path(__file__).parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "zrb_test_conftest_home_isolation", REPO_ROOT / "test" / "conftest.py"
)
assert _SPEC is not None and _SPEC.loader is not None
suite_config = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = suite_config
_SPEC.loader.exec_module(suite_config)


def _real_home() -> str:
    return os.path.realpath(os.environ["PYTEST_ZRB_REAL_HOME"])


def _is_inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return os.path.commonpath([path, root]) == root


def _is_in_real_home(path: str) -> bool:
    """Inside the real home but not in the temp root (on Windows that sits under it)."""
    return _is_inside(path, _real_home()) and not _is_inside(
        path, tempfile.gettempdir()
    )


def _configured_paths() -> Iterator[tuple[str, str]]:
    """Every absolute path `CFG` resolves, whatever store it names."""
    for name in dir(type(CFG)):
        if name.startswith("_"):
            continue
        value = getattr(CFG, name, None)
        if isinstance(value, str) and os.path.isabs(value):
            yield name, value


def test_no_configured_path_resolves_into_the_real_home():
    inside = [
        f"{name}={value}"
        for name, value in _configured_paths()
        if _is_in_real_home(value)
    ]

    assert inside == []


def test_the_usage_log_is_kept_in_temp_whatever_the_environment_says(monkeypatch):
    # A test that drops the variable falls back to `~`: still temp, never real.
    monkeypatch.delenv("ZRB_LLM_USAGE_DIR", raising=False)
    when = datetime(2026, 1, 15, tzinfo=timezone.utc)

    assert not _is_in_real_home(CFG.LLM_USAGE_DIR)
    assert _is_inside(CFG.LLM_USAGE_DIR, tempfile.gettempdir())
    record = record_usage(RunUsage(input_tokens=1), model="leak-probe", when=when)
    try:
        assert record is not None
        assert [r.model for r in read_records()] == ["leak-probe"]
    finally:
        for path in Path(CFG.LLM_USAGE_DIR).glob("*-2026-01.jsonl"):
            path.unlink()


class _WatchedEnviron(dict):
    """A stand-in environment that notes each time `HOME` is missing."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.home_missing = False

    def _watch(self):
        self.home_missing = self.home_missing or "HOME" not in self

    def __delitem__(self, key):
        super().__delitem__(key)
        self._watch()

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self._watch()

    def clear(self):
        super().clear()
        self._watch()


def test_restoring_the_environment_never_leaves_home_unset():
    saved = {"HOME": "/h", "KEPT": "1", "CHANGED": "old", "GONE": "x"}
    environ = _WatchedEnviron(
        {"HOME": "/h", "KEPT": "1", "CHANGED": "new", "ADDED": "y"}
    )

    suite_config.restore_environ(saved, environ)

    assert dict(environ) == saved
    assert not environ.home_missing
