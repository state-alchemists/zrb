"""A missing path comes back with where it probably is."""

import os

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
