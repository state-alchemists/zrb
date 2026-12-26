"""Reading a provider's failure: transient, permanent, or the conversation too long.

pydantic-ai's typed errors are consulted first, because they are decided where the
answer is received; status codes and keywords answer for the errors that arrive
untyped. What is done about each answer is `retry_loop.py`'s.
"""

from __future__ import annotations

import re
import socket
import sys

from zrb.config.config import CFG

# pydantic-ai's missing-key wording (names the vendor variable).
_MISSING_KEY_MESSAGE = re.compile(r"Set the `\w+` environment variable")

# The OpenAI SDK's wording, raised when its client is built before pydantic-ai checks.
_OPENAI_SDK_MISSING_KEY_MESSAGE = re.compile(r"Missing credentials")

# Explicit "no such tool" wording that names the tool. A bare
# "tool ... invalid" is not enough: a 400 for "invalid function arguments" is a
# malformed request, not a call to a nonexistent tool, and telling the model it
# invented a tool name would send it chasing the wrong fix.
_TOOL_WORD = r"(?:tool|function)"

_TOOL_NAME = r"['\"`]?([A-Za-z_][A-Za-z0-9_.-]*)['\"`]?"

_INVALID_TOOL_PATTERNS = (
    re.compile(
        rf"\b(?:unknown|unrecognized|unrecognised)\s+{_TOOL_WORD}"
        rf"(?:\s+name)?\b\s*[:\-]?\s*{_TOOL_NAME}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b{_TOOL_WORD}(?:\s+name)?\b\s+{_TOOL_NAME}\s+(?:is|was)?\s*"
        r"(?:not\s+(?:found|defined|recognized|recognised)|"
        r"does\s+not\s+exist|unknown|missing)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\bno\s+such\s+{_TOOL_WORD}\b\s*[:\-]?\s*{_TOOL_NAME}",
        re.IGNORECASE,
    ),
)

# A token-limit phrase counts as context overflow only next to a word that ties
# it to the request. A billing or validation error that merely says "token
# limit" must not prune the conversation.
_CONTEXT_OVERFLOW_PHRASES = (
    "prompt too long",
    "input too long",
    "context too long",
    "context length",
    "context_length",
    "context window",
    "context_window",
    "maximum context",
    "max context",
    "history too long",
    "messages too long",
)

_TOKEN_LIMIT_PHRASES = (
    "max tokens",
    "maximum tokens",
    "token limit",
    "too many tokens",
    "too many input tokens",
)

_REQUEST_CONTEXT_WORDS = ("context", "message", "history", "prompt", "input")

# What a failure says when the provider could not be reached at all, as the
# socket, the resolver, or a gateway relaying either puts it. A local gateway
# (ollama) answers 502 with the upstream's own words, so the status alone cannot
# tell an outage from a provider's bad moment.
_UNREACHABLE_PHRASES = (
    "no such host",
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "getaddrinfo failed",
    "connection refused",
    "connection reset",
    "network is unreachable",
    "dial tcp",
)

# A provider that could not parse the tool call the model generated. The request
# was fine and the model is not at fault in a way it can learn from: the next
# sample is usually well formed, so the same request is simply sent again.
# Ollama's cloud and local wordings; the second form carries the raw call after it.
_UNPARSABLE_TOOL_CALL_PHRASES = (
    "tool call that could not be parsed",
    "error parsing tool call",
    "failed to parse tool call",
)

# Categories `classify_error_type` returns that no amount of retrying can fix:
# the credentials, the model name, or the request itself is wrong.
_PERMANENT_ERROR_TYPES = frozenset(
    {"authentication_failed", "model_not_found", "invalid_request", "context_length"}
)

# How much of the provider's message fits inside a retry notice beside the
# countdown, which is the part a reader is waiting on.
BRIEF_MESSAGE_LIMIT = 160


def is_prompt_too_long_error(e: Exception) -> bool:
    """Returns True if the exception is a context length / token limit error.

    A typed `ModelContextWindowExceededError` is the provider's own answer. For
    an untyped error, "max tokens"/"token limit" only means context overflow
    when the request itself is named too: a billing or validation 400/429 may
    use the same words without asking the conversation to shrink.
    """
    if _is_typed_model_error(e, "context_window"):
        return True
    err_str = str(e).lower()
    if any(phrase in err_str for phrase in _CONTEXT_OVERFLOW_PHRASES):
        return True
    has_token_limit = any(phrase in err_str for phrase in _TOKEN_LIMIT_PHRASES)
    return has_token_limit and any(word in err_str for word in _REQUEST_CONTEXT_WORDS)


def get_body_message(e: Exception) -> str:
    """Extract the provider's error message from the body, falling back to str(e).

    Providers disagree on the shape: OpenAI and OpenAI-compatible APIs use
    ``{"message": ...}``, Anthropic nests it as ``{"error": {"message": ...}}``,
    and Bedrock capitalises both keys as ``{"Error": {"Message": ...}}``.
    """
    messages = _get_body_messages(e)
    return messages[0] if messages else str(e)


def _get_body_messages(e: Exception) -> list[str]:
    """Every non-empty message the body carries, top-level first."""
    body = getattr(e, "body", None)
    if not isinstance(body, dict):
        return []
    candidates = [body.get("message")]
    error = body.get("error")
    if isinstance(error, dict):
        candidates.append(error.get("message"))
    bedrock_error = body.get("Error")
    if isinstance(bedrock_error, dict):
        candidates.append(bedrock_error.get("Message"))
    return [m for m in candidates if isinstance(m, str) and m]


def brief_error_message(e: Exception) -> str:
    """The provider's message on one line, led by the status code it came with.

    This is printed inside the retry notice, where the countdown has to stay
    visible: a body that arrives as an HTML error page, or as a dict repr
    carrying the whole request, is collapsed to one line and cut rather than
    printed whole. The status code leads because it is what a reader greps for;
    it is not repeated when the message already opens with it.
    """
    message = " ".join(get_body_message(e).split()) or type(e).__name__
    status_code = _get_status_code(e)
    if status_code is not None and not message.startswith(
        f"status_code: {status_code}"
    ):
        message = f"{status_code}: {message}"
    if len(message) > BRIEF_MESSAGE_LIMIT:
        message = message[: BRIEF_MESSAGE_LIMIT - 1].rstrip() + "…"
    return message


def is_invalid_tool_call_error(e: Exception) -> bool:
    """Returns True if the exception is an HTTP 400 caused by an invalid/unknown tool name.

    Reads the body's message, not str(e), to avoid matching wrapper metadata
    such as ``'type': 'invalid_request_error'``, and requires one of the
    provider's explicit no-such-tool phrases to name the tool: "invalid
    function arguments" is a malformed request, not a nonexistent tool.
    """
    status_code = getattr(e, "status_code", None)
    if status_code != 400:
        return False
    message = get_body_message(e)
    return any(pattern.search(message) for pattern in _INVALID_TOOL_PATTERNS)


def is_unparsable_tool_call_error(e: Exception) -> bool:
    """True when the provider could not parse a tool call the model generated.

    It can arrive mid-stream with no status code, or as a 400 or a 500, so only
    the wording decides. Not an invalid tool name (`is_invalid_tool_call_error`):
    the model named a real tool, and the call came out malformed this time.
    Every message in the body is read: a generic top-level "Bad Request" can
    sit above the nested one that says what went wrong.
    """
    message = " ".join([*_get_body_messages(e), str(e)]).lower()
    return any(phrase in message for phrase in _UNPARSABLE_TOOL_CALL_PHRASES)


def is_missing_reasoning_content_error(e: Exception) -> bool:
    """Returns True if the provider rejects history over reasoning_content.

    DeepSeek demands it be echoed back; GLM-5 on Bedrock rejects thinking parts
    with a message-less ValidationException.
    """
    status_code = getattr(e, "status_code", None)
    if status_code != 400:
        return False
    err_str = str(e).lower()
    if "missing reasoning_content" in err_str or "reasoning_content field" in err_str:
        return True
    # Bedrock ValidationException with empty message (GLM-5 pattern)
    body = getattr(e, "body", None)
    if isinstance(body, dict):
        error = body.get("Error", {})
        if isinstance(error, dict):
            code = error.get("Code", "")
            message = error.get("Message", "")
            if code == "ValidationException" and not message:
                return True
    return False


def is_provider_unreachable_error(e: BaseException) -> bool:
    """True when the request never reached a provider that could answer it.

    A network or DNS outage, unlike a 429 or a 500, lasts minutes rather than
    seconds, so it is waited out on its own clock (`LLM_API_OUTAGE_WAIT`)
    rather than on the transient retry count. The cause chain is read too: an
    SDK wraps the socket error it was given.
    """
    seen: set[int] = set()
    current: BaseException | None = e
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if _is_typed_model_error(current, "connection"):
            return True
        if isinstance(current, (ConnectionError, socket.gaierror)):
            return True
        message = str(current).lower()
        if any(phrase in message for phrase in _UNREACHABLE_PHRASES):
            return True
        current = current.__cause__ or current.__context__
    return False


def is_retryable_error(e: Exception) -> bool:
    """Returns True for transient provider errors worth retrying.

    An exhausted quota arrives as a 429 like a rate limit does, but waiting does
    not refill it — pydantic-ai gives it its own class precisely so this can be
    told apart, and the status-code branch below cannot.
    """
    if _is_typed_model_error(e, "quota"):
        return False
    if is_unparsable_tool_call_error(e):
        # Resampling fixes it; read first, since it may come as a 400.
        return True
    if _is_typed_model_error(
        e, "rate_limit", "unavailable", "overloaded", "server", "connection", "timeout"
    ):
        return True
    status_code = _get_status_code(e)
    if status_code is not None:
        return status_code == 429 or status_code >= 500
    msg = str(e).lower()
    return any(
        k in msg
        for k in ("rate limit", "rate_limit", "529", "503", "502", "overloaded")
    )


def is_permanent_error(e: BaseException) -> bool:
    """Returns True for failures a retry cannot fix.

    Not the inverse of `is_retryable_error`: an unrecognized error is neither
    known-transient nor known-permanent, and keeps its retry.
    """
    # lazy: heavy third-party -- pydantic_ai
    from pydantic_ai.exceptions import UserError

    # pydantic-ai's misconfiguration class (missing key, bad model string).
    if isinstance(e, UserError):
        return True
    # An exhausted quota or spend limit: the next attempt fails the same way.
    if _is_typed_model_error(e, "quota"):
        return True
    if not isinstance(e, Exception):
        return False
    return classify_error_type(e) in _PERMANENT_ERROR_TYPES


def should_retry_error(e: BaseException) -> bool:
    """Default `retry_if` for the LLM tasks: retry blips, not misconfiguration."""
    return not is_permanent_error(e)


def classify_error_type(e: Exception) -> str:
    """Classify an exception into Claude Code's StopFailure error-type tokens, else "unknown".

    pydantic-ai's typed errors are consulted first, because they are decided from
    the provider's own code or message where the answer is received, and a status
    code is not enough to tell these apart: an exhausted quota and a rate limit
    are both 429, and OpenRouter and vLLM report a context overflow as a 400 with
    no distinguishing code. The status and keyword branches below stay for errors
    that arrive untyped — a raw SDK exception, or a provider path that has not
    been classified yet.

    A tool call the provider could not parse is `server_error` even when it
    comes as a 400: the request was fine, the provider failed on what the model
    generated, and the hook's token set has no closer word.
    """
    if is_unparsable_tool_call_error(e):
        return "server_error"
    typed = _classify_typed_model_error(e)
    if typed is not None:
        return typed
    return _classify_untyped_error(e)


def get_retry_wait(e: Exception, attempt: int, max_wait: float) -> float:
    """Exponential backoff, honoring ``Retry-After`` when the provider sent one.

    Read from ``ModelHTTPError.retry_after`` (parses the HTTP-date form too) or
    a raw SDK exception's httpx ``response`` headers.
    """
    retry_after = getattr(e, "retry_after", None)
    if isinstance(retry_after, (int, float)):
        return min(float(retry_after), max_wait)
    response = getattr(e, "response", None)
    if response is not None:
        headers = getattr(response, "headers", {})
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if raw is not None:
            try:
                return min(float(raw), max_wait)
            except ValueError:
                pass
    return min(2**attempt, max_wait)


def add_credential_hint(e: Exception) -> Exception:
    """Return *e* with a hint about zrb's own API key when it is a missing-key error.

    A hint is a courtesy, so this may only improve an error, never replace
    it. The import below is among the heaviest in the tree and can raise
    `ImportError` for reasons that have nothing to do with *e*: a shadowed
    `sys.modules` entry, or a module half-initialised while another thread
    imports it. Letting that escape would report this helper's failure in place
    of the real one.
    """
    try:
        # lazy: heavy third-party -- pydantic_ai
        from pydantic_ai.exceptions import UserError
    except ImportError:
        return e

    # An `OpenAIError` instance means the SDK is already loaded, so a session on
    # another vendor never pays for importing it here.
    openai_error = getattr(sys.modules.get("openai"), "OpenAIError", None)
    hinted_type: type[Exception]
    if isinstance(e, UserError) and _MISSING_KEY_MESSAGE.search(str(e)):
        hinted_type = UserError
    elif (
        isinstance(openai_error, type)
        and isinstance(e, openai_error)
        and _OPENAI_SDK_MISSING_KEY_MESSAGE.search(str(e))
    ):
        hinted_type = openai_error
    else:
        return e
    prefix = CFG.ENV_PREFIX
    hint = (
        f"Alternatively, set {prefix}_LLM_API_KEY: zrb sends it only to the "
        f"provider named by {prefix}_LLM_PROVIDER, else by the prefix of "
        f"{prefix}_LLM_MODEL. See docs/configuration/llm-config.md, "
        '"Which API Key Gets Used".'
    )
    hinted = hinted_type(f"{e}\n{hint}")
    hinted.__cause__ = e
    return hinted


def _get_status_code(e: Exception) -> int | None:
    """The HTTP status, from the exception itself or from the response it carries.

    pydantic-ai's `ModelHTTPError` keeps the status on the exception; a raw SDK or
    httpx error keeps it only on `response`. Reading both is what lets the retry
    decision and the retry notice agree on whether there is a status at all.
    """
    status_code = getattr(e, "status_code", None)
    if isinstance(status_code, int):
        return status_code
    response = getattr(e, "response", None)
    response_status = getattr(response, "status_code", None)
    return response_status if isinstance(response_status, int) else None


def _typed_model_errors() -> dict[str, type[Exception]]:
    """pydantic-ai's typed model errors, imported on first use.

    Lazy because this module is imported by the task layer on every path, while
    pydantic-ai is heavy and only reached once something has failed.
    """
    # lazy: heavy third-party -- pydantic_ai
    from pydantic_ai import exceptions as pai

    return {
        "rate_limit": pai.ModelRateLimitError,
        "quota": pai.ModelQuotaExceededError,
        "unavailable": pai.ModelUnavailableError,
        "overloaded": pai.ModelOverloadedError,
        "server": pai.ModelServerError,
        "connection": pai.ModelConnectionError,
        "timeout": pai.ModelTimeoutError,
        "context_window": pai.ModelContextWindowExceededError,
    }


def _is_typed_model_error(e: BaseException, *kinds: str) -> bool:
    """True when *e* is one of pydantic-ai's typed model errors.

    pydantic-ai classifies the provider answer where it is received, for the
    OpenAI-compatible path too (`_model_errors.openai_compatible_category`, which
    reads `context_length_exceeded` and the wording OpenRouter, vLLM and Groq
    use), and for Bedrock and Google by their own mappings. So the type is the
    precise answer and the status code is the approximation; these checks run
    first and the heuristics stay for errors that arrive untyped.
    """
    errors = _typed_model_errors()
    return isinstance(e, tuple(errors[kind] for kind in kinds))


def _classify_typed_model_error(e: Exception) -> str | None:
    """The StopFailure token for a pydantic-ai typed error, or None for an untyped one."""
    if _is_typed_model_error(e, "context_window"):
        return "context_length"
    if _is_typed_model_error(e, "overloaded"):
        return "overloaded"
    if _is_typed_model_error(e, "server"):
        return "server_error"
    if _is_typed_model_error(e, "rate_limit", "quota"):
        return "rate_limit"
    return None


def _classify_untyped_error(e: Exception) -> str:
    """The status-code and keyword branches, for an error pydantic-ai did not classify."""
    msg = str(e).lower()
    token = _token_for_status(e, _get_status_code(e), msg)
    if token is not None:
        return token
    return _token_for_keywords(msg) or "unknown"


def _token_for_status(e: Exception, status_code: int | None, msg: str) -> str | None:
    """The token an HTTP status implies, or None when it decides nothing.

    Transient statuses win over keywords (Ollama's 500 "Maximum context length
    exceeded" is transient), matching `handle_stream_error`'s order.
    """
    if status_code == 429:
        return "rate_limit"
    if status_code is not None and status_code >= 500:
        if status_code == 529 or "overloaded" in msg:
            return "overloaded"
        return "server_error"
    # Credentials and a wrong model are decidable from the status alone, before
    # any keyword: a 401 body that happens to say "token limit" is still an
    # authentication failure, not a conversation to prune.
    if status_code in (401, 403):
        return "authentication_failed"
    if status_code == 404:
        return "model_not_found"
    if is_prompt_too_long_error(e):
        return "context_length"
    if status_code == 400:
        return "invalid_request"
    return None


def _token_for_keywords(msg: str) -> str | None:
    """The token the error text implies, for an error with no decisive status."""
    if "overloaded" in msg or "529" in msg:
        return "overloaded"
    if "rate limit" in msg or "rate_limit" in msg:
        return "rate_limit"
    return None
