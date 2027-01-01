"""The built-in hooks that read declare the reach they read within.

Both run with `auto_approve`, so neither has a user to ask about the file it
opens. Each names the roots its turn could write — the project, its worktrees
and the temp dir — rather than the machine around them.
"""

from __future__ import annotations

import os

from zrb.llm.capabilities.hook.builtin.finish_nudge import (
    create_finish_nudge_hook_config,
)
from zrb.llm.capabilities.hook.builtin.memory_reviewer import (
    create_memory_reviewer_hook_config,
)

from ..conftest import turn_snapshot


def test_the_reviewer_reads_no_further_than_its_turn_could_write(monkeypatch, tmp_path):
    absent_cache = tmp_path / "cache-never-created"
    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.policy.DEFAULT_CACHE_ROOTS", (str(absent_cache),)
    )
    read_paths = create_memory_reviewer_hook_config().config.read_paths
    assert read_paths
    assert os.path.realpath(os.getcwd()) in read_paths
    assert os.path.realpath(str(absent_cache)) not in read_paths
    assert not absent_cache.exists()


def test_the_judge_reads_no_further_than_its_turn_could_write(monkeypatch, tmp_path):
    absent_cache = tmp_path / "cache-never-created"
    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.policy.DEFAULT_CACHE_ROOTS", (str(absent_cache),)
    )
    read_paths = create_finish_nudge_hook_config(turn_snapshot()).read_paths
    assert read_paths
    assert os.path.realpath(os.getcwd()) in read_paths
    assert os.path.realpath(str(absent_cache)) not in read_paths
    assert not absent_cache.exists()
