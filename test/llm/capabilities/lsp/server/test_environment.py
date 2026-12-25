import os

from zrb.llm.capabilities.lsp.server.environment import project_environment


def _make_venv(root):
    bin_dir = root / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    return bin_dir


def _make_worktree(tmp_path, *, main_has_venv=True, with_src=True):
    """A main checkout and a linked worktree, laid out as `git worktree add` does."""
    main = tmp_path / "main"
    worktree = tmp_path / "wt"
    gitdir = main / ".git" / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..\n")
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {gitdir}\n")
    if with_src:
        (worktree / "src").mkdir()
    main_bin = _make_venv(main) if main_has_venv else None
    return main, worktree, main_bin


def test_plain_project_inherits_the_environment(tmp_path):
    assert project_environment(str(tmp_path), is_python=True) is None


def test_own_venv_goes_first_on_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")
    bin_dir = _make_venv(tmp_path)
    env = project_environment(str(tmp_path), is_python=True)
    assert env is not None
    assert env["PATH"].split(os.pathsep) == [str(bin_dir), "/usr/bin"]
    assert env["VIRTUAL_ENV"] == str(tmp_path / ".venv")
    assert "PYTHONPATH" not in env or env["PYTHONPATH"] == os.environ.get(
        "PYTHONPATH", ""
    )


def test_worktree_borrows_the_main_venv_and_leads_with_its_own_src(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("PYTHONPATH", "/existing")
    main, worktree, main_bin = _make_worktree(tmp_path)
    env = project_environment(str(worktree), is_python=True)
    assert env is not None
    assert env["PATH"].split(os.pathsep) == [str(main_bin), "/usr/bin"]
    assert env["VIRTUAL_ENV"] == str(main / ".venv")
    assert env["PYTHONPATH"].split(os.pathsep) == [str(worktree / "src"), "/existing"]


def test_worktree_without_src_dir_uses_its_root(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    _, worktree, _ = _make_worktree(tmp_path, with_src=False)
    env = project_environment(str(worktree), is_python=True)
    assert env is not None
    assert env["PYTHONPATH"] == str(worktree)


def test_worktree_keeps_its_own_venv(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")
    _, worktree, _ = _make_worktree(tmp_path)
    own_bin = _make_venv(worktree)
    env = project_environment(str(worktree), is_python=True)
    assert env is not None
    assert env["PATH"].split(os.pathsep)[0] == str(own_bin)
    assert env["VIRTUAL_ENV"] == str(worktree / ".venv")
    assert str(worktree / "src") not in env.get("PYTHONPATH", "")


def test_worktree_without_any_venv_still_leads_with_its_src(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    _, worktree, _ = _make_worktree(tmp_path, main_has_venv=False)
    env = project_environment(str(worktree), is_python=True)
    assert env is not None
    assert env["PYTHONPATH"] == str(worktree / "src")
    assert env.get("VIRTUAL_ENV") == os.environ.get("VIRTUAL_ENV")


def test_non_python_server_gets_the_venv_but_no_pythonpath(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    main, worktree, _ = _make_worktree(tmp_path)
    env = project_environment(str(worktree), is_python=False)
    assert env is not None
    assert env["VIRTUAL_ENV"] == str(main / ".venv")
    assert "PYTHONPATH" not in env


def test_non_python_server_in_a_worktree_without_venv_is_unchanged(tmp_path):
    _, worktree, _ = _make_worktree(tmp_path, main_has_venv=False)
    assert project_environment(str(worktree), is_python=False) is None


def test_submodule_git_file_is_not_a_worktree(tmp_path):
    """A submodule's `.git` file names a gitdir with no `commondir`."""
    gitdir = tmp_path / "super" / ".git" / "modules" / "sub"
    gitdir.mkdir(parents=True)
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / ".git").write_text(f"gitdir: {gitdir}\n")
    (sub / "src").mkdir()
    assert project_environment(str(sub), is_python=True) is None


def test_relative_gitdir_is_resolved_from_the_worktree(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    main = tmp_path / "main"
    gitdir = main / ".git" / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: ../main/.git/worktrees/wt")
    _make_venv(main)
    env = project_environment(str(worktree), is_python=True)
    assert env is not None
    assert env["VIRTUAL_ENV"] == str(main / ".venv")


def test_bare_repository_worktree_has_no_main_checkout(tmp_path):
    bare = tmp_path / "repo.git"
    gitdir = bare / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {gitdir}")
    assert project_environment(str(worktree), is_python=True) is None


def test_directory_git_marker_is_a_plain_project(tmp_path):
    (tmp_path / ".git").mkdir()
    assert project_environment(str(tmp_path), is_python=True) is None
