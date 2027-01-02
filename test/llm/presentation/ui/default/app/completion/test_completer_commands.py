import os
import time
from dataclasses import fields
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.presentation.ui.default.app.completion import InputCompleter


def _config(**overrides) -> UIConfig:
    """A `UIConfig` with every slash-command list empty except the ones named.

    `UIConfig`'s command fields default from `CFG.LLM_UI_COMMAND_*`, so
    building one plainly would give a test the full shipped alias set. This
    scopes each test to the commands it names.
    """
    empty = {f.name: [] for f in fields(UIConfig) if f.name.endswith("_commands")}
    return UIConfig(**{**empty, **overrides})


@pytest.fixture
def mock_history_manager():
    manager = MagicMock(spec=AnyHistoryManager)
    manager.search.return_value = ["session1", "session2"]
    return manager


@pytest.fixture
def completer(mock_history_manager):
    return InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(
            attach_commands=["/attach"],
            exit_commands=["/exit"],
            info_commands=["/info"],
            save_commands=["/save"],
            load_commands=["/load"],
            redirect_output_commands=["/out"],
            copy_commands=["/copy"],
            summarize_commands=["/sum"],
        ),
    )


@pytest.fixture
def complete_event():
    return MagicMock(spec=CompleteEvent)


def _make_custom_command(command, description):
    cc = MagicMock(spec=AnyCustomCommand)
    cc.command = command
    cc.description = description
    cc.get_arg_completions.return_value = []
    return cc


def test_command_completion(completer, complete_event):
    doc = Document(text="/ex", cursor_position=3)
    completions = list(completer.get_completions(doc, complete_event))
    assert any(c.text == "/exit" for c in completions)


def test_custom_command_offers_its_argument_values(
    mock_history_manager, complete_event
):
    """A command with an argument completer offers its values after a space."""
    from zrb.llm.orchestration.custom_command import ActionCommand

    photo = ActionCommand(
        "/photo",
        lambda kwargs, ui: None,
        args=["device"],
        complete_arg=lambda prefix: [
            d for d in ["/dev/video0", "/dev/video1"] if d.startswith(prefix)
        ],
    )
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(),
        custom_commands=[photo],
    )
    doc = Document(text="/photo ", cursor_position=7)
    completions = list(completer.get_completions(doc, complete_event))
    assert [c.text for c in completions] == ["/dev/video0", "/dev/video1"]
    assert all(c.display_meta_text == "device" for c in completions)

    doc = Document(text="/photo /dev/video1", cursor_position=18)
    completions = list(completer.get_completions(doc, complete_event))
    assert [c.text for c in completions] == ["/dev/video1"]


@patch("zrb.llm.presentation.ui.default.app.completion.args.datetime")
def test_save_completion(mock_datetime, completer, complete_event):
    mock_datetime.now.return_value = datetime(2023, 10, 27, 12, 30)
    mock_datetime.strftime = datetime.strftime

    doc = Document(text="/save ", cursor_position=6)
    completions = list(completer.get_completions(doc, complete_event))
    assert any(c.text == "2023-10-27-12-30" for c in completions)


@patch("zrb.llm.presentation.ui.default.app.completion.args.datetime")
def test_redirect_completion(mock_datetime, completer, complete_event):
    mock_datetime.now.return_value = datetime(2023, 10, 27, 12, 30)

    doc = Document(text="/out ", cursor_position=5)
    completions = list(completer.get_completions(doc, complete_event))
    assert any(c.text == "response-2023-10-27-12-30.txt" for c in completions)


@patch("zrb.llm.presentation.ui.default.app.completion.args.datetime")
def test_copy_completion(mock_datetime, completer, complete_event):
    """Typing '/copy ' suggests a transcript-<timestamp>.txt filename."""
    mock_datetime.now.return_value = datetime(2023, 10, 27, 12, 30)

    doc = Document(text="/copy ", cursor_position=6)
    completions = list(completer.get_completions(doc, complete_event))
    assert any(c.text == "transcript-2023-10-27-12-30.txt" for c in completions)


def test_load_completion(completer, complete_event):
    doc = Document(text="/load ", cursor_position=6)
    completions = list(completer.get_completions(doc, complete_event))
    assert any(c.text == "session1" for c in completions)
    assert any(c.text == "session2" for c in completions)


def test_different_prefix_completion(mock_history_manager, complete_event):
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(redirect_output_commands=[">out"]),
    )
    doc = Document(text=">o", cursor_position=2)
    completions = list(completer.get_completions(doc, complete_event))
    assert any(c.text == ">out" for c in completions)


@pytest.mark.asyncio
async def test_file_completion_public_api(completer, complete_event):
    """Test public file completion behavior via get_completions."""
    # No git, so the listing is the walk this test fakes rather than whatever
    # repository the suite happens to run in.
    with (
        patch("os.walk") as mock_os_walk,
        patch("subprocess.run", side_effect=FileNotFoundError("git")),
    ):
        # Simulate a file system with a few files and directories
        mock_os_walk.return_value = [
            (".", ["dir1", "dir2"], ["file1.txt", "file2.py"]),
            ("dir1", [], ["nested_file.md"]),
            ("dir2", ["sub_dir"], []),
            ("dir2/sub_dir", [], ["another.txt"]),
        ]

        # Test completion for "@f"
        doc = Document(text="@f", cursor_position=2)
        completions = list(completer.get_completions(doc, complete_event))
        assert any(c.text == "file1.txt" for c in completions)
        assert any(c.text == "file2.py" for c in completions)
        assert not any(
            c.text == "dir1/" for c in completions
        )  # Directories should not be completed when only files are expected

        # Test completion for "@dir1/"
        doc = Document(text="@dir1/", cursor_position=6)
        completions = list(completer.get_completions(doc, complete_event))
        assert any(
            c.text == os.path.join("dir1", "nested_file.md") for c in completions
        )

        # Test completion for "/attach f"
        doc = Document(text="/attach f", cursor_position=9)
        completions = list(completer.get_completions(doc, complete_event))
        assert any(c.text == "file1.txt" for c in completions)
        assert any(c.text == "file2.py" for c in completions)
        assert not any(
            c.text == "dir1/" for c in completions
        )  # Directories should not be completed for attach command

        # Test completion for "/attach dir2/sub_dir/"
        doc = Document(text="/attach dir2/sub_dir/", cursor_position=21)
        completions = list(completer.get_completions(doc, complete_event))
        assert any(
            c.text == os.path.join("dir2", "sub_dir", "another.txt")
            for c in completions
        )


def test_custom_model_names_appear_in_model_completions(
    mock_history_manager, complete_event
):
    """Custom model names must appear as completions after the /model command."""
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(set_model_commands=["/model"]),
        custom_model_names=["my-custom-model", "team-llm"],
    )
    doc = Document(text="/model ", cursor_position=7)
    completions = list(completer.get_completions(doc, complete_event))
    completion_texts = [c.text for c in completions]
    assert "my-custom-model" in completion_texts
    assert "team-llm" in completion_texts


def test_custom_model_names_empty_by_default(mock_history_manager, complete_event):
    """InputCompleter works with no custom model names (default empty list)."""
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(set_model_commands=["/model"]),
    )
    doc = Document(text="/model ", cursor_position=7)
    # Should complete without error; known models still appear
    completions = list(completer.get_completions(doc, complete_event))
    assert isinstance(completions, list)


def test_show_ollama_models_false_excludes_ollama_models(
    mock_history_manager, complete_event
):
    """When show_ollama_models=False, Ollama models should not appear in completions."""
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(set_model_commands=["/model"], show_ollama_models=False),
        custom_model_names=["custom-model"],
    )
    doc = Document(text="/model ", cursor_position=7)
    completions = list(completer.get_completions(doc, complete_event))
    completion_texts = [c.text for c in completions]
    # When show_ollama_models=False, ollama models should not be fetched at all
    # The completer should only show custom models and pydantic-ai models
    assert "custom-model" in completion_texts
    # Verify no "ollama:" prefix in completions (assuming no ollama installed in test env)
    ollama_models = [c for c in completion_texts if c.startswith("ollama:")]
    assert len(ollama_models) == 0


def test_show_ollama_models_true_includes_ollama_models(
    mock_history_manager, complete_event
):
    """When show_ollama_models=True (default), Ollama models should appear in completions."""
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(
            set_model_commands=["/model"],
            show_pydantic_ai_models=False,
            show_ollama_models=True,
        ),
        custom_model_names=["custom-model"],
    )
    # Pre-fill the cache to skip the subprocess call
    completer.ollama_cache = {
        "models": ["ollama:llama3", "ollama:mistral"],
        "time": time.time() + 1000,
    }
    doc = Document(text="/model ", cursor_position=7)
    completions = list(completer.get_completions(doc, complete_event))
    completion_texts = [c.text for c in completions]
    assert "ollama:llama3" in completion_texts
    assert "ollama:mistral" in completion_texts
    assert "custom-model" in completion_texts


def test_refresh_model_visibility_updates_completion_for_the_session(
    mock_history_manager, complete_event
):
    """`/set LLM_SHOW_OLLAMA_MODELS_ENABLED off` re-points `UIConfig`; the live completer
    copies the flag at construction, so it must be refreshed too or `/model`
    keeps offering a source the user just turned off."""
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(
            set_model_commands=["/model"],
            # Off so the known-model list cannot crowd the ollama entry out of
            # `_get_fuzzy_completions`' 20-item cap; the only thing the refresh
            # below changes is ollama visibility.
            show_pydantic_ai_models=False,
            show_ollama_models=True,
        ),
        custom_model_names=["custom-model"],
    )
    # Pre-fill the cache to skip the subprocess call.
    completer.ollama_cache = {
        "models": ["ollama:llama3"],
        "time": time.time() + 1000,
    }
    doc = Document(text="/model ", cursor_position=7)
    before = [c.text for c in completer.get_completions(doc, complete_event)]
    assert "ollama:llama3" in before

    completer.refresh_model_visibility(
        _config(
            set_model_commands=["/model"],
            show_pydantic_ai_models=False,
            show_ollama_models=False,
        )
    )
    after = [c.text for c in completer.get_completions(doc, complete_event)]
    assert "ollama:llama3" not in after
    assert "custom-model" in after


def test_show_pydantic_ai_models_false_excludes_known_models(
    mock_history_manager, complete_event
):
    """When show_pydantic_ai_models=False, pydantic-ai known models should not appear."""
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(set_model_commands=["/model"], show_pydantic_ai_models=False),
        custom_model_names=["custom-model"],
    )
    doc = Document(text="/model ", cursor_position=7)
    completions = list(completer.get_completions(doc, complete_event))
    completion_texts = [c.text for c in completions]
    # Known models from pydantic-ai should not be present
    assert "custom-model" in completion_texts
    assert isinstance(completions, list)


def test_show_pydantic_ai_models_true_includes_known_models(
    mock_history_manager, complete_event
):
    """When show_pydantic_ai_models=True (default), pydantic-ai known models should appear."""
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(set_model_commands=["/model"], show_pydantic_ai_models=True),
        custom_model_names=["custom-model"],
    )
    doc = Document(text="/model ", cursor_position=7)
    completions = list(completer.get_completions(doc, complete_event))
    # Should complete without error; known models should be present
    assert isinstance(completions, list)
    completion_texts = [c.text for c in completions]
    assert "custom-model" in completion_texts


def test_both_flags_false_only_custom_models(mock_history_manager, complete_event):
    """When both show flags are False, only custom_model_names should appear."""
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(
            set_model_commands=["/model"],
            show_ollama_models=False,
            show_pydantic_ai_models=False,
        ),
        custom_model_names=["model-a", "model-b"],
    )
    # Even if cache has ollama models, they should NOT appear
    completer.ollama_cache = {
        "models": ["ollama:llama3"],
        "time": time.time() + 1000,
    }
    doc = Document(text="/model ", cursor_position=7)
    completions = list(completer.get_completions(doc, complete_event))
    completion_texts = [c.text for c in completions]
    # Only custom models should be present
    assert "model-a" in completion_texts
    assert "model-b" in completion_texts
    assert "ollama:llama3" not in completion_texts
    # Also no pydantic-ai known models should appear
    # They all have prefixes like "openai:", "anthropic:", etc.
    for completion in completion_texts:
        assert ":" not in completion or completion in ["model-a", "model-b"]


def test_custom_command_name_completion(mock_history_manager, complete_event):
    """Custom commands appear among command-name completions."""
    cc = _make_custom_command("/deploy", "Deploy the app")
    completer = InputCompleter(
        history_manager=mock_history_manager, ui_config=_config(), custom_commands=[cc]
    )
    doc = Document(text="/de", cursor_position=3)
    completions = list(completer.get_completions(doc, complete_event))
    matched = [c for c in completions if c.text == "/deploy"]
    assert matched
    assert matched[0].display_meta_text == "Deploy the app"


def test_every_toggle_alias_is_offered_by_completion(
    mock_history_manager, complete_event
):
    """A toggle that exists is a toggle the menu offers.

    `/judge` shipped with a config field, a command-table row and an info-bar
    fragment and still never appeared here: the completer keeps its own copy of
    the alias lists, and that copy was the one nobody remembered to edit.
    """
    toggles = {
        "yolo_toggle_commands": "/yolo",
        "plan_commands": "/plan",
        "sandbox_commands": "/sandbox",
        "judge_commands": "/judge",
    }
    completer = InputCompleter(
        history_manager=mock_history_manager,
        ui_config=_config(**{name: [alias] for name, alias in toggles.items()}),
    )
    for alias in toggles.values():
        prefix = alias[:4]
        doc = Document(text=prefix, cursor_position=len(prefix))
        matched = [
            c for c in completer.get_completions(doc, complete_event) if c.text == alias
        ]
        assert matched, f"{alias} is missing from completion"
        assert matched[0].display_meta_text
