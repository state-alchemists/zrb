"""A missing path comes back with where it probably is."""

import os
import pathlib
import subprocess

import pytest

from zrb.llm.contracts.shared import path_miss
from zrb.llm.contracts.shared.ambient_state import set_active_worktree
from zrb.llm.contracts.shared.path_miss import (
    describe_missing_claim_paths,
    describe_missing_path,
    find_similar_paths,
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "src" / "pkg" / "contracts" / "markdown").mkdir(parents=True)
    (root / "src" / "pkg" / "contracts" / "markdown" / "workflow.md").write_text("x")
    (root / "src" / "pkg" / "main.py").write_text("x")
    (root / "node_modules" / "dep").mkdir(parents=True)
    (root / "node_modules" / "dep" / "workflow.md").write_text("x")
    (root / ".git").mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    set_active_worktree(str(root))
    yield root
    set_active_worktree("")


def test_a_relative_path_that_exists_under_the_project_root_is_reported(project):
    hint = describe_missing_path("src/pkg/main.py", os.path.abspath("src/pkg/main.py"))

    assert str(project / "src" / "pkg" / "main.py") in hint
    assert "relative to the project root" in hint


def test_a_project_directory_prefix_is_dropped_to_find_the_path(project):
    hint = describe_missing_path(
        "proj/src/pkg/main.py", "/nowhere/proj/src/pkg/main.py"
    )

    assert str(project / "src" / "pkg" / "main.py") in hint


def test_a_single_component_is_not_stripped_down_to_a_guess(project):
    # `main.py` is not at the root, so only the similar-name search may answer.
    hint = describe_missing_path("main.py", os.path.abspath("main.py"))

    assert "relative to the project root" not in hint
    assert str(project / "src" / "pkg" / "main.py") in hint


def test_a_moved_file_is_found_by_its_basename(project):
    hint = describe_missing_path(
        "contracts/shared/workflow.md", "/nowhere/contracts/shared/workflow.md"
    )

    assert hint.startswith("Similar existing paths: ")
    assert str(project / "src/pkg/contracts/markdown/workflow.md") in hint


def test_suggestions_skip_dependency_directories_and_cap_at_three(project):
    for i in range(5):
        (project / f"workflow{i}.md").write_text("x")

    found = find_similar_paths("/gone/workflow.md", str(project))

    assert len(found) == 3
    assert not any("node_modules" in path for path in found)


def test_an_exact_basename_outranks_a_fuzzy_one(project):
    (project / "workflow_helpers.py").write_text("x")

    found = find_similar_paths("/gone/workflow.md", str(project))

    assert found[0].endswith(os.path.join("markdown", "workflow.md"))


def test_nothing_similar_gives_no_hint(project):
    assert describe_missing_path("zzz/qqq.txt", "/nowhere/zzz/qqq.txt") == ""


def test_the_search_stops_at_the_entry_cap(project, monkeypatch):
    monkeypatch.setattr(path_miss, "MAX_VISITED_ENTRIES", 1)

    assert find_similar_paths("/gone/main.py", str(project)) == []


def test_a_claim_path_that_no_longer_exists_is_marked(project):
    note = describe_missing_claim_paths(
        "Rules live in src/pkg/main.py and src/old/layout.py, see https://x.io/a/b."
    )

    assert note == " (not found here: src/old/layout.py)"


def test_a_claim_with_existing_or_no_paths_is_not_marked(project):
    assert describe_missing_claim_paths("See src/pkg/main.py") == ""
    assert describe_missing_claim_paths("Use and/or, 2026/12/25, TCP/IP.") == ""


def test_only_the_first_paths_of_a_claim_are_checked(project):
    claim = " ".join(f"a/b{i}.py" for i in range(10))

    note = describe_missing_claim_paths(claim)

    assert note.count(".py") == path_miss.MAX_CLAIM_PATH_CHECKS


def test_a_hidden_file_is_never_suggested(project):
    (project / ".secrets").mkdir()
    (project / ".secrets" / "workflow.md").write_text("x")
    (project / ".workflow.md").write_text("x")

    found = find_similar_paths("/gone/workflow.md", str(project))

    assert found
    assert not any("/." in path for path in found)


def test_a_gitignored_file_is_never_suggested(project):
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / ".gitignore").write_text("build/\n")
    (project / "build").mkdir()
    (project / "build" / "secrets.txt").write_text("x")
    (project / "docs").mkdir()
    (project / "docs" / "secrets.txt").write_text("x")

    found = find_similar_paths("/gone/secrets.txt", str(project))

    assert found == [str(project / "docs" / "secrets.txt")]


def test_a_gitignored_file_is_not_offered_as_the_project_relative_path(project):
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / ".gitignore").write_text("build/\n")
    (project / "build").mkdir()
    (project / "build" / "secrets.txt").write_text("x")

    hint = describe_missing_path("build/secrets.txt", "/nowhere/build/secrets.txt")

    assert "secrets.txt" not in hint


def test_a_path_the_caller_refuses_to_read_is_never_suggested(project):
    denied = project / "src" / "pkg" / "contracts"

    found = find_similar_paths(
        "/gone/workflow.md",
        str(project),
        is_readable=lambda path: not path.startswith(str(denied)),
    )

    assert found == []


def test_a_claim_path_existing_only_in_the_cwd_is_missing_in_an_active_worktree(
    project,
):
    (pathlib.Path.cwd() / "only_here").mkdir()
    (pathlib.Path.cwd() / "only_here" / "note.md").write_text("x")

    note = describe_missing_claim_paths("See only_here/note.md")

    assert note == " (not found here: only_here/note.md)"


def test_a_claim_path_existing_in_the_cwd_is_found_without_a_worktree(
    project, monkeypatch
):
    set_active_worktree("")
    (pathlib.Path.cwd() / "only_here").mkdir()
    (pathlib.Path.cwd() / "only_here" / "note.md").write_text("x")

    assert describe_missing_claim_paths("See only_here/note.md") == ""


def test_an_absolute_claim_path_outside_the_root_is_never_marked(
    project, tmp_path, monkeypatch
):
    outside = tmp_path / "protected"
    outside.mkdir()
    (outside / "present.txt").write_text("x")
    statted = []
    real_exists = os.path.exists
    monkeypatch.setattr(
        os.path, "exists", lambda p: statted.append(str(p)) or real_exists(p)
    )

    for name in ("present.txt", "missing.txt"):
        assert describe_missing_claim_paths(f"See {outside.as_posix()}/{name}") == ""
    assert describe_missing_claim_paths("See ../elsewhere/gone/x.txt") == ""
    assert not any(str(outside) in p for p in statted)


def test_an_absolute_claim_path_inside_the_root_is_marked_when_missing(project):
    claimed = f"{project.as_posix()}/src/old/layout.py"

    note = describe_missing_claim_paths(f"See {claimed}")

    assert note == f" (not found here: {claimed})"


def test_a_dotdot_escape_from_the_root_is_never_marked(project):
    assert describe_missing_claim_paths("See src/../../gone/dir/x.txt") == ""


def test_a_symlink_leading_out_of_the_root_is_never_marked(project, tmp_path):
    outside = tmp_path / "protected"
    outside.mkdir()
    try:
        os.symlink(outside, project / "link")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")

    assert describe_missing_claim_paths("See link/token/secret.txt") == ""


def test_a_denied_claim_path_inside_the_root_is_never_marked(project):
    denied = str(project / "src" / "pkg")

    note = describe_missing_claim_paths(
        "See src/pkg/gone.py and src/old/layout.py",
        is_readable=lambda path: not path.startswith(denied),
    )

    assert note == " (not found here: src/old/layout.py)"


@pytest.mark.parametrize(
    "claim",
    [
        "See C:\\Users\\x\\proj/src/a.py",
        "See C:/Users/x/proj/src/old/layout.py",
        "See D:\\proj\\src\\old\\layout.py.",
        "See \\\\server\\share\\proj\\src/old/layout.py",
        "(C:\\Users\\x\\proj/src/a.py)",
    ],
)
def test_a_windows_absolute_path_is_one_token_never_a_relative_fragment(project, claim):
    assert describe_missing_claim_paths(claim) == ""


def test_a_windows_path_does_not_hide_a_relative_path_beside_it(project):
    note = describe_missing_claim_paths("C:\\Users\\x\\a.py and src/old/layout.py")

    assert note == " (not found here: src/old/layout.py)"


@pytest.mark.parametrize(
    "claim",
    [
        "See github.com/acme/project/docs",
        "See www.example.com/a/b",
        "See example.org/a/b.png.",
        "See https://github.com/acme/project/docs",
        "See //cdn.example.net/lib/x.js",
        "See user@gitlab.io/group/repo",
    ],
)
def test_a_url_without_a_scheme_is_not_a_path(project, claim):
    assert describe_missing_claim_paths(claim) == ""


def test_paths_with_dots_in_their_names_are_still_checked(project):
    note = describe_missing_claim_paths(
        "See src/zrb/file.py, ./x/y.md and docs/a.b/c.md"
    )

    assert note == " (not found here: src/zrb/file.py, ./x/y.md, docs/a.b/c.md)"
