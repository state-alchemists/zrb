from typing import Any

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.config.model_resolver import (
    ModelResolver,
    ModelSpec,
    model_name_of,
    model_spec_of,
    resolve_configured_model,
    resolve_configured_multimodal_model,
    resolve_configured_small_model,
    resolve_model_spec,
)


@pytest.fixture
def resolver() -> ModelResolver:
    return ModelResolver()


def test_resolve_non_string_model_passed_through(resolver: ModelResolver):
    marker: Any = object()
    assert resolver.resolve(marker) is marker


def test_resolve_none_passed_through(resolver: ModelResolver):
    assert resolver.resolve(None) is None


def test_resolve_native_provider_returned_as_is(resolver: ModelResolver):
    assert resolver.resolve("anthropic:claude-3-opus") == "anthropic:claude-3-opus"


def test_resolve_openai_without_credentials_returned_as_is(resolver: ModelResolver):
    assert resolver.resolve("openai:gpt-4o") == "openai:gpt-4o"


def test_resolve_unknown_provider_without_credentials_returned_as_is(
    resolver: ModelResolver,
):
    assert resolver.resolve("totally-unknown-provider:some-model") == (
        "totally-unknown-provider:some-model"
    )


def test_resolve_openai_with_api_key_resolves_to_model_object(resolver: ModelResolver):
    from pydantic_ai.models.openai import OpenAIChatModel

    resolved = resolver.resolve("openai:gpt-4o", api_key="secret")

    assert isinstance(resolved, OpenAIChatModel)


def test_resolve_unknown_provider_with_api_key_resolves_to_model_object(
    resolver: ModelResolver,
):
    from pydantic_ai.models.openai import OpenAIChatModel

    resolved = resolver.resolve("totally-unknown-provider:some-model", api_key="secret")

    assert isinstance(resolved, OpenAIChatModel)


def test_resolve_unknown_provider_with_explicit_string_provider(
    resolver: ModelResolver,
):
    "A provider name is not a provider: it carries no credentials. This used"
    from pydantic_ai.models.openai import OpenAIChatModel

    resolved = resolver.resolve(
        "totally-unknown-provider:some-model",
        api_key="secret",
        provider="custom-provider",
    )

    assert isinstance(resolved, OpenAIChatModel)
    assert resolved.model_name == "some-model"
    assert resolved.provider.client.api_key == "secret"


def test_resolve_unknown_provider_string_without_credentials_stays_a_name(
    resolver: ModelResolver,
):
    "Nothing to attach means nothing to build, so the name passes through --"
    assert (
        resolver.resolve("totally-unknown-provider:some-model", provider="custom")
        == "totally-unknown-provider:some-model"
    )


def test_resolve_model_without_provider_prefix_defaults_to_openai(
    resolver: ModelResolver,
):
    resolved = resolver.resolve("gpt-4o", api_key="secret")

    from pydantic_ai.models.openai import OpenAIChatModel

    assert isinstance(resolved, OpenAIChatModel)


def test_resolve_configured_model_uses_cfg_default(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MODEL", "anthropic:claude-3-opus")
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)

    assert resolve_configured_model() == "anthropic:claude-3-opus"


def test_resolve_configured_model_explicit_override_wins(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MODEL", "anthropic:claude-3-opus")
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)

    assert resolve_configured_model("openai:gpt-4o") == "openai:gpt-4o"


def test_resolve_configured_small_model_uses_cfg_small_model(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MODEL", "openai:gpt-4o")
    monkeypatch.setattr(CFG, "LLM_SMALL_MODEL", "anthropic:claude-3-haiku")
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)

    assert resolve_configured_small_model() == "anthropic:claude-3-haiku"


def test_resolve_configured_small_model_falls_back_to_main_model(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MODEL", "openai:gpt-4o")
    monkeypatch.setattr(CFG, "LLM_SMALL_MODEL", None)
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)

    assert resolve_configured_small_model() == "openai:gpt-4o"


def test_resolve_configured_small_model_prefers_current_run_model(monkeypatch):
    "A `/model deepseek:...` switch must carry the summarizer/journal with it:"
    from zrb.llm.contracts.shared.agent_state import current_model

    monkeypatch.setattr(CFG, "LLM_MODEL", "openai:gpt-4o")
    monkeypatch.setattr(CFG, "LLM_SMALL_MODEL", None)
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)
    token = current_model.set("deepseek:deepseek-chat")
    try:
        assert resolve_configured_small_model() == "deepseek:deepseek-chat"
    finally:
        current_model.reset(token)


def test_resolve_configured_small_model_cfg_small_model_beats_run_model(monkeypatch):
    "An explicitly configured small model still outranks the run's model."
    from zrb.llm.contracts.shared.agent_state import current_model

    monkeypatch.setattr(CFG, "LLM_MODEL", "openai:gpt-4o")
    monkeypatch.setattr(CFG, "LLM_SMALL_MODEL", "anthropic:claude-3-haiku")
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)
    token = current_model.set("deepseek:deepseek-chat")
    try:
        assert resolve_configured_small_model() == "anthropic:claude-3-haiku"
    finally:
        current_model.reset(token)


def test_resolve_configured_small_model_explicit_override_wins(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MODEL", "openai:gpt-4o")
    monkeypatch.setattr(CFG, "LLM_SMALL_MODEL", "anthropic:claude-3-haiku")
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)

    assert resolve_configured_small_model("openai:gpt-4o-mini") == "openai:gpt-4o-mini"


def test_resolve_configured_multimodal_model_prefers_run_override(monkeypatch):
    "`/model multimodal <name>` outranks `CFG.LLM_MULTIMODAL_MODEL`."
    from zrb.llm.contracts.shared.agent_state import current_multimodal_model

    monkeypatch.setattr(CFG, "LLM_MULTIMODAL_MODEL", "openai:gpt-4o")
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)
    token = current_multimodal_model.set("google-gla:gemini-2.5-flash")
    try:
        assert resolve_configured_multimodal_model() == "google-gla:gemini-2.5-flash"
    finally:
        current_multimodal_model.reset(token)


def test_resolve_configured_multimodal_model_never_falls_back_to_main_model(
    monkeypatch,
):
    "No multimodal model configured stays `None` — a text-only main model"
    from zrb.llm.contracts.shared.agent_state import current_model

    monkeypatch.setattr(CFG, "LLM_MULTIMODAL_MODEL", "")
    monkeypatch.setattr(CFG, "LLM_MODEL", "openai:gpt-4o")
    token = current_model.set("deepseek:deepseek-chat")
    try:
        assert resolve_configured_multimodal_model() is None
    finally:
        current_model.reset(token)


def test_resolve_configured_multimodal_model_none_when_unconfigured(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MULTIMODAL_MODEL", None)

    assert resolve_configured_multimodal_model() is None


def test_resolve_configured_multimodal_model_uses_cfg(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MULTIMODAL_MODEL", "openai:gpt-4o")
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)

    assert resolve_configured_multimodal_model() == "openai:gpt-4o"


def test_resolve_configured_multimodal_model_explicit_override_wins(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MULTIMODAL_MODEL", "openai:gpt-4o")
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)

    assert (
        resolve_configured_multimodal_model("anthropic:claude-3-opus")
        == "anthropic:claude-3-opus"
    )


def test_module_singleton_is_model_resolver_instance():
    from zrb.llm.contracts.config.model_resolver import model_resolver

    assert isinstance(model_resolver, ModelResolver)


def test_hooks_default_to_none(resolver: ModelResolver):
    assert resolver.model_getter is None
    assert resolver.model_renderer is None


def test_model_getter_setter_rejects_non_callable(resolver: ModelResolver):
    with pytest.raises(TypeError, match="model_getter"):
        resolver.model_getter = "not-callable"  # type: ignore[assignment]


def test_model_renderer_setter_rejects_non_callable(resolver: ModelResolver):
    with pytest.raises(TypeError, match="model_renderer"):
        resolver.model_renderer = "not-callable"  # type: ignore[assignment]


def test_model_getter_setter_accepts_none(resolver: ModelResolver):
    resolver.model_getter = lambda m: m
    resolver.model_getter = None
    assert resolver.model_getter is None


def test_resolve_applies_model_getter_then_model_renderer(resolver: ModelResolver):
    calls = []

    def getter(model):
        calls.append(("getter", model))
        return f"got:{model}"

    def renderer(model):
        calls.append(("renderer", model))
        return f"rendered:{model}"

    resolver.model_getter = getter
    resolver.model_renderer = renderer

    resolved = resolver.resolve("totally-unknown-provider:some-model")

    assert resolved == "rendered:got:totally-unknown-provider:some-model"
    assert calls == [
        ("getter", "totally-unknown-provider:some-model"),
        ("renderer", "got:totally-unknown-provider:some-model"),
    ]


def test_resolve_without_hooks_is_unaffected(resolver: ModelResolver):
    assert resolver.resolve("anthropic:claude-3-opus") == "anthropic:claude-3-opus"


def test_resolve_hooks_do_not_fire_for_non_string_model(resolver: ModelResolver):
    marker: Any = object()
    resolver.model_getter = lambda m: pytest.fail("model_getter must not run")
    resolver.model_renderer = lambda m: pytest.fail("model_renderer must not run")

    assert resolver.resolve(marker) is marker


def test_resolve_configured_model_applies_global_hooks(monkeypatch):
    from zrb.llm.contracts.config.model_resolver import model_resolver

    monkeypatch.setattr(CFG, "LLM_MODEL", "bsim:gemini-3.5-flash")
    monkeypatch.setattr(CFG, "LLM_API_KEY", None)
    monkeypatch.setattr(CFG, "LLM_BASE_URL", None)
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)
    monkeypatch.setattr(model_resolver, "_model_getter", None)
    monkeypatch.setattr(model_resolver, "_model_renderer", lambda m: f"proxy:{m}")

    assert resolve_configured_model() == "proxy:bsim:gemini-3.5-flash"


def test_model_name_of_keeps_a_name_and_empty_settings():
    assert model_name_of(None) is None
    assert model_name_of("ollama:deepseek-v4.1-flash:cloud") == (
        "ollama:deepseek-v4.1-flash:cloud"
    )


def test_model_name_of_names_a_model_object_the_way_the_resolver_reads_it():
    """The vendor and the model name are what survive a model object; the
    prefix they spell is what `resolve_configured_model` reads back."""
    assert model_name_of(_run_model_of("https://run.example/v1", "run-secret")) == (
        "openai:gpt-4o"
    )


def test_model_name_of_does_not_prefix_a_name_that_already_carries_one():
    class _AlreadyPrefixed:
        model_name = "ollama:deepseek-v4.1-flash:cloud"
        system = "ollama"

    class _NothingNameable:
        pass

    assert model_name_of(_AlreadyPrefixed()) == "ollama:deepseek-v4.1-flash:cloud"
    assert model_name_of(_NothingNameable()) is None


def test_model_spec_of_a_name_is_none():
    """A name keeps resolving through the configured credentials; a spec is for
    what the config never held."""
    assert model_spec_of(None) is None
    assert model_spec_of("ollama:deepseek-v4.1-flash:cloud") is None


def test_model_spec_of_a_model_without_a_provider_is_none():
    """`TestModel` and a function model own no client, so no loop binds them,
    and a name cannot rebuild them either."""

    class _Providerless:
        model_name = "test"

    assert model_spec_of(_Providerless()) is None


def test_model_spec_carries_the_runs_own_endpoint_and_key():
    """A run given its own model object never put its credentials in the config,
    so what a hook rebuilds from has to carry them."""
    spec = model_spec_of(_run_model_of("https://run.example/v1", "run-secret"))

    assert spec is not None
    assert spec.name == "openai:gpt-4o"
    assert str(spec.base_url).rstrip("/") == "https://run.example/v1"
    assert spec.api_key == "run-secret"


def test_a_spec_keeps_its_key_out_of_repr_and_str():
    spec = ModelSpec(name="openai:gpt-4o", api_key="run-secret")

    assert "run-secret" not in repr(spec)
    assert "run-secret" not in str(spec)
    assert str(spec) == "openai:gpt-4o"


def test_resolve_model_spec_builds_on_the_specs_credentials_not_the_configs(
    monkeypatch,
):
    monkeypatch.setattr(CFG, "LLM_API_KEY", "config-secret")
    monkeypatch.setattr(CFG, "LLM_BASE_URL", "https://config.example/v1")
    monkeypatch.setattr(CFG, "LLM_PROVIDER", None)
    spec = ModelSpec(
        name="openai:gpt-4o",
        api_key="run-secret",
        base_url="https://run.example/v1",
    )

    model = resolve_model_spec(spec)

    assert model.provider.client.api_key == "run-secret"
    assert str(model.provider.client.base_url).rstrip("/") == "https://run.example/v1"


def _run_model_of(base_url: str, api_key: str):
    """A model a caller built itself, on an endpoint and key of its own."""
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    return OpenAIChatModel(
        model_name="gpt-4o", provider=OpenAIProvider(base_url=base_url, api_key=api_key)
    )
