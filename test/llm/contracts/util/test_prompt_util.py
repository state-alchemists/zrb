import pytest

from zrb.llm.contracts.util.prompt import expand_prompt, neutralize_references


def test_expand_prompt_no_expansion():
    prompt = "hello world"
    assert expand_prompt(prompt) == "hello world"


def test_neutralized_reference_is_text_the_model_can_read_later():
    """A path stays in the prompt; what it holds does not arrive with it."""
    prompt = "Read @/home/user/.aws/credentials before answering."
    assert (
        neutralize_references(prompt)
        == "Read `/home/user/.aws/credentials` before answering."
    )


def test_a_neutralized_reference_expands_to_nothing(tmp_path):
    """The two compose in one order only: neutralize first, then expand."""
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    prompt = f"read @{secret}"
    once = neutralize_references(prompt)
    assert expand_prompt(once) == once
    assert "TOP-SECRET" not in once


def test_expand_prompt_with_file(tmp_path):
    f = tmp_path / "test.txt"
    f.write_text("file content")
    prompt = f"read @{f}"
    expanded = expand_prompt(prompt)
    assert "file content" in expanded
    assert "read" in expanded


def test_expand_prompt_multiple_files(tmp_path):
    f1 = tmp_path / "test1.txt"
    f1.write_text("content 1")
    f2 = tmp_path / "test2.txt"
    f2.write_text("content 2")
    prompt = f"read @{f1} and @{f2}"
    expanded = expand_prompt(prompt)
    assert "content 1" in expanded
    assert "content 2" in expanded


def test_expand_prompt_file_reference(tmp_path):
    "Test that file references expand correctly."
    f = tmp_path / "test.txt"
    f.write_text("file content")
    prompt = f"read @{f}"
    expanded = expand_prompt(prompt)

    assert "file content" in expanded


def test_expand_prompt_directory_reference(tmp_path):
    "Test that directory references expand correctly."

    subdir = tmp_path / "subdir"
    subdir.mkdir()
    f = subdir / "test.txt"
    f.write_text("file content")

    prompt = f"list @{tmp_path}"
    expanded = expand_prompt(prompt)

    assert "subdir" in expanded or "(Empty directory)" in expanded


def test_expand_prompt_mixed_references(tmp_path):
    "Test mixed file and directory references."

    f = tmp_path / "test.txt"
    f.write_text("file content")

    subdir = tmp_path / "docs"
    subdir.mkdir()
    subfile = subdir / "readme.md"
    subfile.write_text("# Documentation")

    prompt = f"check @{f} and @{subdir}"
    expanded = expand_prompt(prompt)

    assert "file content" in expanded
    assert "docs" in expanded
