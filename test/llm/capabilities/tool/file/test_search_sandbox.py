"""Sandbox deny-read enforcement inside Grep (ripgrep and os.walk paths)."""

from __future__ import annotations

import os
import shutil
from unittest.mock import patch

import pytest

from zrb.llm.capabilities.sandbox import SandboxPolicy, sandbox_policy
from zrb.llm.capabilities.tool.file import search as file_search_mod
from zrb.llm.capabilities.tool.file import search_files


def _sandboxed(project, deny_dir):
    return sandbox_policy(
        SandboxPolicy(
            enabled=True,
            writable_paths=(str(project),),
            deny_read_paths=(str(deny_dir),),
        )
    )


@pytest.mark.skipif(not shutil.which("rg"), reason="requires ripgrep (rg)")
def test_ripgrep_excludes_denied_roots_before_matching_without_leaking_count(tmp_path):
    """rg receives anchored exclusions so denied files are never read or counted."""
    project = tmp_path / "proj"
    project.mkdir()
    (project / "ok.py").write_text("needle here\n")
    # A same-named directory nested elsewhere must NOT be excluded by an anchored glob.
    nested = tmp_path / "sub" / "secrets"
    nested.mkdir(parents=True)
    (nested / "public.py").write_text("needle here\n")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "key.py").write_text("needle TOP_SECRET\n")

    with _sandboxed(project, secrets):
        result = search_files("needle", path=str(tmp_path))

    files = [entry["file"] for entry in result["results"]]
    assert any(f.endswith("ok.py") for f in files)
    assert any(f.endswith("public.py") for f in files)
    assert not any("key.py" in f for f in files)
    assert "TOP_SECRET" not in repr(result)
    # Because rg excluded secrets before matching, no match-count oracle leaks.
    assert "warning" not in result


@pytest.mark.skipif(not shutil.which("rg"), reason="requires ripgrep (rg)")
def test_ripgrep_does_not_run_when_target_is_inside_deny_root(tmp_path):
    """Direct calls targeting a denied directory never invoke rg."""
    project = tmp_path / "proj"
    project.mkdir()
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "key.py").write_text("needle TOP_SECRET\n")

    with (
        _sandboxed(project, secrets),
        patch.object(file_search_mod.subprocess, "run") as mock_run,
    ):
        result = search_files("needle", path=str(secrets))

    mock_run.assert_not_called()
    assert result["results"] == []
    assert "sandbox deny-read" in result["warning"]


def test_os_walk_prunes_denied_directories_without_opening_files_inside(tmp_path):
    """The Python fallback prunes denied directories instead of scanning their files."""
    project = tmp_path / "proj"
    project.mkdir()
    (project / "ok.py").write_text("needle here\n")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "a.py").write_text("needle 1\n")
    (secrets / "b.py").write_text("needle 2\n")

    opened: list[str] = []
    real_get_matches = file_search_mod.get_file_matches

    def _spy(path, *args, **kwargs):
        opened.append(str(path))
        return real_get_matches(path, *args, **kwargs)

    with (
        patch("zrb.llm.capabilities.tool.file.search.shutil.which", return_value=None),
        patch.object(file_search_mod, "get_file_matches", side_effect=_spy),
        _sandboxed(project, secrets),
    ):
        result = search_files("needle", path=str(tmp_path))

    assert any(p.endswith("ok.py") for p in opened)
    assert not any("secrets" in p for p in opened)
    assert "sandbox deny-read" in result["warning"]


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX symlinks")
@pytest.mark.parametrize("use_ripgrep", [True, False], ids=["ripgrep", "os_walk"])
def test_a_file_symlinked_into_a_deny_root_is_never_read(tmp_path, use_ripgrep):
    """A link inside the searched directory cannot smuggle a denied file's text out.

    The gate judged the directory it was given; the per-file check in the scan
    resolves each link, so both search paths refuse one that lands in a deny root.
    """
    if use_ripgrep and not shutil.which("rg"):
        pytest.skip("requires ripgrep (rg)")
    project = tmp_path / "proj"
    project.mkdir()
    (project / "ok.py").write_text("needle here\n")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "key.txt").write_text("needle TOP_SECRET\n")
    (project / "link.txt").symlink_to(secrets / "key.txt")

    opened: list[str] = []
    real_get_matches = file_search_mod.get_file_matches

    def _spy(path, *args, **kwargs):
        opened.append(str(path))
        return real_get_matches(path, *args, **kwargs)

    which = None if not use_ripgrep else shutil.which("rg")
    with (
        patch("zrb.llm.capabilities.tool.file.search.shutil.which", return_value=which),
        patch.object(file_search_mod, "get_file_matches", side_effect=_spy),
        _sandboxed(project, secrets),
    ):
        result = search_files("needle", path=str(project))

    assert "TOP_SECRET" not in repr(result)
    assert not any(p.endswith("link.txt") for p in opened)
    assert any(p.endswith("ok.py") for p in opened)
