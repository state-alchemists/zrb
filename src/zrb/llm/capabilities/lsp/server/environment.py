"""The process environment an LSP server is launched with.

A Python server resolves imports with the `python` on its `PATH`. zrb installed
with pipx or uv carries its own interpreter, so the project's virtualenv has to
come first. A linked git worktree has no virtualenv of its own: it borrows the
main checkout's, whose editable install points at the *main* source tree, so the
worktree's own source roots must also lead the import path.
"""

import os

# Where a virtualenv keeps its executables: POSIX, then Windows.
_VENV_BIN_DIRS = ("bin", "Scripts")


def project_environment(root_path: str, *, is_python: bool) -> dict[str, str] | None:
    """zrb's environment adjusted for the project at *root_path*, or None.

    The project's `.venv` goes first on `PATH`. A linked worktree without one
    falls back to the main checkout's `.venv`, and (for a Python server) puts the
    worktree's source roots first on `PYTHONPATH`, ahead of the editable install.
    None means the server inherits zrb's environment unchanged.
    """
    venv_dir = _find_venv_dir(root_path)
    main_root = None
    if venv_dir is None:
        main_root = _main_worktree_root(root_path)
        if main_root is not None:
            venv_dir = _find_venv_dir(main_root)
    env = dict(os.environ)
    changed = False
    if venv_dir is not None:
        bin_dir = _venv_bin_dir(venv_dir)
        env["PATH"] = os.pathsep.join(
            part for part in (bin_dir, env.get("PATH", "")) if part
        )
        env["VIRTUAL_ENV"] = venv_dir
        changed = True
    if is_python and main_root is not None:
        env["PYTHONPATH"] = os.pathsep.join(
            part
            for part in (_source_root(root_path), env.get("PYTHONPATH", ""))
            if part
        )
        changed = True
    return env if changed else None


def _find_venv_dir(root_path: str) -> str | None:
    venv_dir = os.path.join(root_path, ".venv")
    return venv_dir if _venv_bin_dir(venv_dir) else None


def _venv_bin_dir(venv_dir: str) -> str:
    for bin_name in _VENV_BIN_DIRS:
        bin_dir = os.path.join(venv_dir, bin_name)
        if os.path.isdir(bin_dir):
            return bin_dir
    return ""


def _source_root(root_path: str) -> str:
    """`<root>/src` for a src-layout project, else the root itself."""
    src_dir = os.path.join(root_path, "src")
    return src_dir if os.path.isdir(src_dir) else root_path


def _main_worktree_root(root_path: str) -> str | None:
    """The main checkout of a linked worktree at *root_path*, or None.

    A linked worktree's `.git` is a file: `gitdir: <main>/.git/worktrees/<name>`,
    and that directory's `commondir` file points back at `<main>/.git`. A
    submodule's `.git` file has no `commondir`, so it reads as not a worktree.
    """
    git_file = _read_text(os.path.join(root_path, ".git"))
    if git_file is None or not git_file.startswith("gitdir:"):
        return None
    gitdir = _resolve(root_path, git_file[len("gitdir:") :].strip())
    commondir = _read_text(os.path.join(gitdir, "commondir"))
    if commondir is None:
        return None
    common_dir = _resolve(gitdir, commondir.strip())
    if os.path.basename(common_dir) != ".git":
        return None  # bare repository: no main checkout to borrow from
    return os.path.dirname(common_dir)


def _resolve(base_dir: str, path: str) -> str:
    return os.path.normpath(os.path.join(base_dir, path))


def _read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as file:
            return file.read().strip()
    except (OSError, UnicodeDecodeError):
        return None
