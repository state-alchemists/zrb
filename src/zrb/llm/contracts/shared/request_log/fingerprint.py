"""Canonical message fingerprinting and prompt digest calculation."""

from __future__ import annotations

import hashlib
import json
import weakref
from collections import OrderedDict
from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pydantic_ai.messages import ModelMessage

DIGEST_CHARS = 12
_MAX_FINGERPRINT_CACHE = 4096
_FINGERPRINT_CACHE: OrderedDict[
    int, tuple["weakref.ref[ModelMessage]", bytes, "tuple[tuple[str, int, int], ...]"]
] = OrderedDict()

# Bookkeeping fields excluded from provider wire payloads.
_UNSENT_KEYS = frozenset(
    {
        "timestamp",
        "id",
        "run_id",
        "conversation_id",
        "metadata",
        "provider_details",
        "provider_name",
        "provider_url",
        "provider_response_id",
        "history_digest",
        "failed_attempts",
        "state",
        "usage",
        "model_name",
        "model_id",
        "finish_reason",
        "canonical_system",
        "workspace_ref",
    }
)


def prompt_digest(messages: Iterable["ModelMessage"]) -> str:
    """Return the digest a request sending *messages* files as ``prompt_hash``."""
    hasher = hashlib.sha256()
    for message in messages:
        hasher.update(fingerprint_message(message))
    return hasher.hexdigest()[:DIGEST_CHARS]


def fingerprint_message(message: "ModelMessage") -> bytes:
    """Return the canonical 32-byte digest of wire-visible fields in *message*."""
    msg_id = id(message)
    shape = _get_message_shape(message)
    cached = _FINGERPRINT_CACHE.get(msg_id)
    if cached is not None:
        ref, digest, cached_shape = cached
        if ref() is message and cached_shape == shape:
            _FINGERPRINT_CACHE.move_to_end(msg_id)
            return digest
    digest = _compute_fingerprint(message)
    try:
        ref = weakref.ref(
            message, lambda dead_ref, mid=msg_id: _evict_fingerprint(dead_ref, mid)
        )
    except TypeError:
        return digest
    _FINGERPRINT_CACHE[msg_id] = (ref, digest, shape)
    _FINGERPRINT_CACHE.move_to_end(msg_id)
    while len(_FINGERPRINT_CACHE) > _MAX_FINGERPRINT_CACHE:
        _FINGERPRINT_CACHE.popitem(last=False)
    return digest


def _get_message_shape(
    message: "ModelMessage",
) -> tuple[tuple[str, int, int], ...]:
    head = ("instructions", *_get_value_key(getattr(message, "instructions", None)))
    return (
        head,
        *(
            (str(getattr(part, "part_kind", "?")), *_get_content_key(part))
            for part in message.parts
        ),
    )


def _get_content_key(part: object) -> tuple[int, int]:
    content = getattr(part, "content", None)
    if content is None:
        content = getattr(part, "args", None)
    return _get_value_key(content)


def _get_value_key(value: object) -> tuple[int, int]:
    if isinstance(value, str):
        return len(value), hash(value)
    if isinstance(value, dict):
        text = json.dumps(value, sort_keys=True, default=str)
        return len(text), hash(text)
    return -1, id(value)


def _evict_fingerprint(dead_ref: "weakref.ref[ModelMessage]", msg_id: int) -> None:
    entry = _FINGERPRINT_CACHE.get(msg_id)
    if entry is not None and entry[0] is dead_ref:
        _FINGERPRINT_CACHE.pop(msg_id, None)


def _compute_fingerprint(message: "ModelMessage") -> bytes:
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelMessagesTypeAdapter

    (raw,) = json.loads(ModelMessagesTypeAdapter.dump_json([message]))
    canonical = json.dumps(
        _strip_unsent_keys(raw), sort_keys=True, ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).digest()


def _strip_unsent_keys(value: object) -> object:
    if isinstance(value, dict):
        return {
            key: _strip_unsent_keys(item)
            for key, item in value.items()
            if key not in _UNSENT_KEYS
        }
    if isinstance(value, list):
        return [_strip_unsent_keys(item) for item in value]
    return value
