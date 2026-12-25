"""Omit ``content: null`` from tool-call-only OpenAI-compatible messages.

The patch targets pydantic-ai's private serializer; history sanitization is the
complementary object-layer safeguard. `run_agent` applies it once per process."""

from typing import Any

from zrb.config.config import CFG

# Vendors whose pydantic-ai model class has its own SDK and wire format, so the
# OpenAI serializer is never reached. Anything not listed (OpenAI itself, every
# OpenAI-compatible vendor, a wrapper of unknown contents) keeps the patch.
_NATIVE_VENDORS = frozenset(
    {
        "anthropic",
        "bedrock",
        "cohere",
        "google",
        "google-gla",
        "google-vertex",
        "groq",
        "huggingface",
        "mistral",
        "xai",
    }
)


_MODELS_PREFIX = "pydantic_ai.models."
_MAX_WRAPPER_DEPTH = 8


def needs_openai_patch(model: object) -> bool:
    """Whether *model* may serialize through pydantic-ai's OpenAI chat model.

    Decided from the model's name or its class's module, never by importing the
    OpenAI SDK, so a session on a native vendor does not load it for a patch it
    will not use. A model that cannot be classified answers True.
    """
    for _ in range(_MAX_WRAPPER_DEPTH):
        if isinstance(model, str):
            vendor = model.split(":", 1)[0] if ":" in model else "openai"
            return vendor not in _NATIVE_VENDORS
        module = type(model).__module__
        if module == "pydantic_ai.models.wrapper":
            model = model.wrapped  # type: ignore[attr-defined]
            continue
        if module.startswith(_MODELS_PREFIX):
            vendor = module[len(_MODELS_PREFIX) :].split(".", 1)[0]
            return vendor not in _NATIVE_VENDORS
        return True
    return True


def patch_openai_model_response_serialization():
    """Monkey-patch pydantic-ai's OpenAI model to omit ``content: null`` in assistant messages with tool calls.

    If pydantic-ai renames or restructures the internal it targets, the patch can
    no longer apply — and DeepSeek (and other OpenAI-compatible providers)
    silently regress to ``content: null`` rejections. The failure path logs a
    warning instead of swallowing the exception, so that regression is
    diagnosable.
    """
    try:
        # lazy: heavy third-party
        from pydantic_ai.models.openai import OpenAIChatModel

        # Verify the exact attribute being overwritten exists. A rename
        # upstream would otherwise let the patch land on a new/unrelated
        # attribute (or no-op) without anyone noticing.
        ctx_cls = getattr(OpenAIChatModel, "_MapModelResponseContext", None)
        if ctx_cls is None or not hasattr(ctx_cls, "_into_message_param"):
            CFG.LOGGER.warning(
                "OpenAI content:null patch not applied: "
                "OpenAIChatModel._MapModelResponseContext._into_message_param "
                "is missing (pydantic-ai internals changed). DeepSeek and other "
                "OpenAI-compatible providers may reject tool-call-only messages."
            )
            return

        def _patched_into_message_param(self) -> dict[str, Any] | None:
            # Mirrors upstream apart from the `content` branch below.
            # A response with neither text nor tool calls has no assistant
            # message to send: emitting `{"role": "assistant", "content": null}`
            # for it is a 400 on the Chat Completions API.
            if not self.texts and not self.tool_calls:
                return None
            message_param: dict[str, Any] = {"role": "assistant"}
            if self.thinkings:
                for field_name, contents in self.thinkings.items():
                    message_param[field_name] = "\n\n".join(contents)
            if self.texts:
                message_param["content"] = "\n\n".join(self.texts)
            # No `else`: with tool calls present the key is omitted entirely,
            # which is what DeepSeek and other OpenAI-compatible APIs require.
            if self.tool_calls:
                message_param["tool_calls"] = self.tool_calls
            return message_param

        ctx_cls._into_message_param = _patched_into_message_param
    except Exception as e:
        # Best-effort — never let a patch failure crash agent startup, but make
        # it visible so a silent provider regression can be traced.
        CFG.LOGGER.warning(f"Failed to apply OpenAI content:null patch: {e}")
