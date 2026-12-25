from unittest.mock import MagicMock

import pytest

from zrb.llm.contracts.util.capabilities import (
    ModelCapabilities,
    ModelCapabilityRegistry,
    is_known_model,
    media_type_modality,
    model_capabilities,
)


@pytest.fixture(autouse=True)
def _reset_singleton():
    "Ensure user-registered overrides don't leak between tests."
    model_capabilities.clear()
    yield
    model_capabilities.clear()


@pytest.mark.parametrize(
    "model_name",
    [
        "openai:gpt-4o",
        "openai:gpt-4o-mini",
        "openai:gpt-4-turbo",
        "openai:gpt-5",
        "anthropic:claude-haiku-3.5",
        "anthropic:claude-sonnet-4-6",
        "anthropic:claude-opus-4-7",
        "google:gemini-1.5-flash",
        "google:gemini-2.0-pro",
        "ollama:llava",
        "ollama:pixtral-12b",
    ],
)
def test_image_input_supported_for_known_vision_models(model_name):
    assert model_capabilities.get(model_name).supports_image_input is True


@pytest.mark.parametrize(
    "model_name",
    [
        "openai:gpt-3.5-turbo",
        "openai:gpt-4-0314",
        "openai:gpt-4-0613",
        "anthropic:claude-haiku-3",
        "anthropic:claude-instant-1",
        "ollama:llama3:8b",
        "ollama:qwen2.5",
    ],
)
def test_image_input_unsupported_for_text_only_models(model_name):
    assert model_capabilities.get(model_name).supports_image_input is False


@pytest.mark.parametrize(
    "model_name",
    [
        "openai:gpt-6-astra",
        "anthropic:claude-haiku-5-5",
        "zai:glm-5.3-flash",
        "zai:glm-5v-turbo",
        "moonshotai:kimi-k3",
        "moonshotai:kimi-k2.6",
        "minimax:MiniMax-M3",
        "alibaba:qwen3.8-max",
        "xai:grok-build-0.1",
        "deepseek:deepseek-flash",
        "deepseek:deepseek-v4-flash-vision-exp",
        "ollama:deepseek-v4.1-flash:cloud",
    ],
)
def test_image_input_supported_for_current_vision_models(model_name):
    assert model_capabilities.get(model_name).supports_image_input is True


@pytest.mark.parametrize(
    "model_name",
    [
        "zai:glm-5.3",
        "minimax:MiniMax-M2.7",
        "alibaba:qwen-max",
        # Routed to V4.1-Flash or not depending on which DeepSeek page you read.
        "deepseek:deepseek-v4-pro",
    ],
)
def test_image_input_unsupported_for_current_text_only_models(model_name):
    assert model_capabilities.get(model_name).supports_image_input is False


def test_audio_input_recognised_for_audio_capable_models():
    assert model_capabilities.get("openai:gpt-4o").supports_audio_input is True
    assert (
        model_capabilities.get("openai:gpt-4o-mini-audio").supports_audio_input is True
    )
    assert model_capabilities.get("google:gemini-1.5-pro").supports_audio_input is True
    assert model_capabilities.get("ollama:qwen2-audio").supports_audio_input is True


def test_audio_input_unsupported_for_non_audio_models():
    assert model_capabilities.get("openai:gpt-3.5-turbo").supports_audio_input is False
    assert (
        model_capabilities.get("anthropic:claude-opus-4-7").supports_audio_input
        is False
    )
    assert model_capabilities.get("ollama:llava").supports_audio_input is False


def test_video_input_only_for_gemini_class():
    assert (
        model_capabilities.get("google:gemini-1.5-flash").supports_video_input is True
    )
    assert model_capabilities.get("google:gemini-2.0-pro").supports_video_input is True
    assert model_capabilities.get("openai:gpt-4o").supports_video_input is False
    assert (
        model_capabilities.get("anthropic:claude-opus-4-7").supports_video_input
        is False
    )


def test_context_window_is_known_for_documented_model_families():
    assert model_capabilities.get("openai:gpt-4o").context_window == 128_000
    assert model_capabilities.get("openai:gpt-4.1").context_window == 1_000_000
    assert (
        model_capabilities.get("anthropic:claude-sonnet-3.5").context_window == 200_000
    )
    assert model_capabilities.get("google:gemini-2.5-pro").context_window == 1_000_000
    assert model_capabilities.get("local:unknown").context_window is None


def test_context_window_is_known_for_current_model_families():
    assert model_capabilities.get("openai:gpt-5.6-luna").context_window == 1_050_000
    assert model_capabilities.get("openai:gpt-6-astra").context_window == 1_050_000
    assert model_capabilities.get("anthropic:claude-opus-5").context_window == 1_000_000
    assert (
        model_capabilities.get("google-gla:gemini-4-argon").context_window == 1_000_000
    )
    assert model_capabilities.get("deepseek:deepseek-flash").context_window == 1_000_000
    assert model_capabilities.get("moonshotai:kimi-k3").context_window == 1_000_000
    assert model_capabilities.get("moonshotai:kimi-k2.6").context_window == 256_000
    assert model_capabilities.get("alibaba:qwen3.5-max").context_window == 1_000_000
    # Only the flagship cloud tier is verified at 1M -- a normal open-weight
    # Qwen release must not inherit that window and skip pruning it cannot
    # actually fit.
    assert model_capabilities.get("ollama:qwen2.5:7b").context_window is None
    assert model_capabilities.get("ollama:qwen3:30b").context_window is None


def test_parallel_tool_calls_unknown_for_general_models():

    assert model_capabilities.get("openai:gpt-4o").supports_parallel_tool_calls is None
    assert (
        model_capabilities.get(
            "anthropic:claude-sonnet-4-6"
        ).supports_parallel_tool_calls
        is None
    )


@pytest.mark.parametrize(
    "model_name",
    [
        "ollama:minimax-m2.7:cloud",
        "ollama:glm-4.7:cloud",
    ],
)
def test_parallel_tool_calls_known_unsupported_models(model_name):
    assert model_capabilities.get(model_name).supports_parallel_tool_calls is False


@pytest.mark.parametrize(
    "model_name",
    [
        "ollama:minimax-m2.7:cloud",
        "ollama:glm-4.7:cloud",
        "ollama:deepseek-v4.1-flash:cloud",
    ],
)
def test_forced_tool_choice_is_known_to_be_ignored_on_the_cloud_tier(model_name):
    """The tier takes `tool_choice` and answers in prose anyway, which is what
    lets a voice turn accept text instead of generating the reply twice."""
    assert model_capabilities.get(model_name).supports_forced_tool_choice is False


def test_forced_tool_choice_unknown_for_general_models():
    assert model_capabilities.get("openai:gpt-4o").supports_forced_tool_choice is None
    assert (
        model_capabilities.get("ollama:qwen2.5:7b").supports_forced_tool_choice is None
    )


@pytest.mark.parametrize(
    "model_name",
    [
        "google-gla:gemini-2.5-flash",
        "google-gla:gemini-2.5-pro",
        "google-vertex:gemini-3-pro-preview",
        "google-gla:gemini-4-argon",
        "google-gla:gemma-4-26b-a4b-it",
        "ollama:gemma4:e4b",
    ],
)
def test_thinking_summary_supported_for_gemini_2_5_and_newer(model_name):
    assert model_capabilities.get(model_name).supports_thinking_summary is True


@pytest.mark.parametrize(
    "model_name",
    [
        "google-gla:gemini-1.5-flash",
        "google-gla:gemini-2.0-flash",
        "google-gla:gemma-3-27b-it",
        "ollama:gemma3:12b",
        "openai:gpt-5",
        "anthropic:claude-sonnet-4-6",
    ],
)
def test_thinking_summary_unsupported_outside_gemini_2_5_and_newer(model_name):
    assert model_capabilities.get(model_name).supports_thinking_summary is False


def test_get_returns_defaults_for_none_and_empty():
    defaults = ModelCapabilities()
    assert model_capabilities.get(None) == defaults
    assert model_capabilities.get("") == defaults


def test_supports_modality_returns_false_for_unknown_modality_string():

    assert model_capabilities.supports_modality("openai:gpt-4o", "lidar") is False


def test_supports_modality_dispatches_per_modality():
    assert model_capabilities.supports_modality("openai:gpt-4o", "image") is True
    assert model_capabilities.supports_modality("openai:gpt-4o", "audio") is True
    assert model_capabilities.supports_modality("openai:gpt-4o", "video") is False
    assert (
        model_capabilities.supports_modality("google:gemini-2.0-pro", "video") is True
    )


def test_pydantic_ai_model_instance_resolved_via_model_name():
    fake = MagicMock()
    fake.model_name = "gpt-4o-mini"
    assert model_capabilities.get(fake).supports_image_input is True


def test_model_instance_keeps_the_colon_of_an_ollama_tag():
    # `OllamaModel("deepseek-v4.1-flash:cloud")`: the tag is part of the name.
    fake = MagicMock()
    fake.model_name = "deepseek-v4.1-flash:cloud"
    assert model_capabilities.supports_modality(fake, "image") is True
    assert model_capabilities.supports_modality(
        "ollama:deepseek-v4.1-flash:cloud", "image"
    )


def test_magic_mock_without_real_string_name_treated_as_unknown():
    mock = MagicMock()
    assert is_known_model(mock) is False
    assert model_capabilities.get(mock) == ModelCapabilities()


def test_is_known_model_truthiness():
    assert is_known_model("openai:gpt-4o") is True
    assert is_known_model(None) is False
    assert is_known_model("") is False


@pytest.mark.parametrize(
    "media_type, expected",
    [
        ("image/png", "image"),
        ("image/jpeg", "image"),
        ("audio/wav", "audio"),
        ("audio/mpeg", "audio"),
        ("video/mp4", "video"),
        ("application/pdf", "document"),
        ("application/msword", "document"),
        (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "document",
        ),
        ("text/plain", None),
        ("text/csv", None),
        ("", None),
    ],
)
def test_media_type_modality_maps_mime_heads(media_type, expected):
    assert media_type_modality(media_type) == expected


def test_document_input_supported_for_known_vision_models():
    assert model_capabilities.get("openai:gpt-4o").supports_document_input is True
    assert (
        model_capabilities.get("anthropic:claude-opus-4-7").supports_document_input
        is True
    )


def test_document_input_unsupported_for_text_only_models():
    assert (
        model_capabilities.get("openai:gpt-3.5-turbo").supports_document_input is False
    )
    assert (
        model_capabilities.get("anthropic:claude-haiku-3").supports_document_input
        is False
    )


def test_document_input_denied_where_only_images_are_documented():
    "Reading an image is not reading a PDF, even for the same model."
    deepseek = model_capabilities.get("deepseek:deepseek-flash")
    assert deepseek.supports_image_input is True
    assert deepseek.supports_document_input is False

    flash = model_capabilities.get("google-gla:gemini-2.5-flash")
    assert flash.supports_image_input is True
    assert flash.supports_video_input is True
    assert flash.supports_document_input is False

    pro = model_capabilities.get("google-gla:gemini-2.5-pro")
    assert pro.supports_document_input is True


def test_supports_modality_dispatches_document():
    assert model_capabilities.supports_modality("openai:gpt-4o", "document") is True
    assert (
        model_capabilities.supports_modality("openai:gpt-3.5-turbo", "document")
        is False
    )


def test_register_override_takes_priority_over_pattern_table():

    model_capabilities.register("gpt-4o", supports_image_input=False)
    assert model_capabilities.get("openai:gpt-4o").supports_image_input is False


def test_register_override_is_partial():

    model_capabilities.register("gpt-4o", supports_parallel_tool_calls=False)
    caps = model_capabilities.get("openai:gpt-4o")
    assert caps.supports_parallel_tool_calls is False
    assert caps.supports_image_input is True
    assert caps.supports_audio_input is True


def test_register_unknown_field_raises_type_error():
    with pytest.raises(TypeError, match="Unknown capability field"):
        model_capabilities.register("anything", supports_nonsense=True)


def test_register_most_recent_wins():
    model_capabilities.register("gpt-4o", supports_image_input=False)
    model_capabilities.register("gpt-4o", supports_image_input=True)
    assert model_capabilities.get("openai:gpt-4o").supports_image_input is True


def test_clear_drops_overrides_but_preserves_builtins():
    model_capabilities.register("gpt-4o", supports_image_input=False)
    model_capabilities.clear()

    assert model_capabilities.get("openai:gpt-4o").supports_image_input is True


def test_override_can_force_parallel_tool_calls_back_on():

    model_capabilities.register("minimax-m2\\.7", supports_parallel_tool_calls=None)
    caps = model_capabilities.get("ollama:minimax-m2.7:cloud")
    assert caps.supports_parallel_tool_calls is None


def test_override_pattern_is_case_insensitive():
    model_capabilities.register("GPT-4O", supports_image_input=False)
    assert model_capabilities.get("openai:gpt-4o").supports_image_input is False


def test_separate_registry_instances_have_independent_state():

    isolated = ModelCapabilityRegistry()
    isolated.register("gpt-4o", supports_image_input=False)

    assert isolated.get("openai:gpt-4o").supports_image_input is False

    assert model_capabilities.get("openai:gpt-4o").supports_image_input is True
