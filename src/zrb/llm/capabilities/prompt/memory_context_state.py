"""The per-conversation record a memory delta diffs against, persisted in `.state/`.

`SessionState` says which fact versions the block knew (`known`), which claims
it actually put in front of the model (`shown`), and which core it carried. It is
keyed by the owning conversation, or by the process when there is none, so a CLI
run's first turn starts its own clock instead of inheriting the last run's.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TypeGuard

from zrb.llm.contracts.memory import paths, render
from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.util.owner_only import makedirs_owner_only, write_text_owner_only

# Serializes state and rotation read-modify-write cycles inside one process;
# atomic temp-file + `os.replace` protects cross-process readers from torn JSON.
STATE_LOCK = threading.RLock()

_PROCESS_START = datetime.now().replace(microsecond=0).isoformat()

# The fallback key `get_session_ownership_key` returns outside a chat run.
_FALLBACK_KEY = "default"


@dataclass(frozen=True)
class SessionState:
    known: list[str]
    shown: list[str]
    diary: str
    core_ids: list[str] | None = None
    core_scope: str | None = None
    core_offsets: dict[str, int] | None = None


def read_session_state() -> SessionState | None:
    payload = read_json_object(paths.state_path(get_session_key()))
    if payload is None:
        return None
    known = _parse_str_list(payload.get("known"))
    if known is None:
        return None
    shown = _parse_str_list(payload.get("shown"))
    if shown is None:
        # A file without `shown` names its known ids only: every fact counts as shown.
        shown = [render.id_of(item) for item in known]
    diary = payload.get("diary")
    core_scope = payload.get("core_scope")
    return SessionState(
        known=known,
        shown=shown,
        diary=diary if isinstance(diary, str) else "",
        core_ids=_parse_str_list(payload.get("core_ids")),
        core_scope=core_scope if isinstance(core_scope, str) else None,
        core_offsets=parse_offset_map(payload.get("core_offsets")),
    )


def write_session_state(state: SessionState) -> None:
    """Persist *state*; a failed write costs a repeated claim, not the turn."""
    payload: dict[str, object] = {
        "known": list(state.known),
        "shown": list(state.shown),
        "diary": state.diary,
    }
    if state.core_ids is not None:
        payload["core_ids"] = list(state.core_ids)
    if state.core_scope is not None:
        payload["core_scope"] = state.core_scope
    if state.core_offsets is not None:
        payload["core_offsets"] = dict(state.core_offsets)
    with STATE_LOCK:
        try:
            write_json_atomic(paths.state_path(get_session_key()), payload)
        except OSError:
            pass


def record_block_baseline(
    facts: Sequence[Fact],
    core_ids: Sequence[str],
    today_entry,
    keep_shown: bool = True,
    *,
    active_scope: str | None = None,
    core_offsets: dict[str, int] | None = None,
) -> None:
    """Write the state a later delta diffs against, even for an empty block.

    An empty store is a first turn too: without the record, a fact remembered
    during that turn has nothing to be "new" against.

    `known` is the store as of this turn, so a delta reports changes rather than
    the whole store. `shown` is what the cap rendered, so "forget this claim" is
    only said about a claim the model was given. The diary key is the version the
    block could show, so a retired day leaves none.
    """
    with STATE_LOCK:
        delivered = list(core_ids)
        shown = _merge_recalled_claim_ids(delivered) if keep_shown else delivered
        write_session_state(
            SessionState(
                known=[render.claim_key(fact) for fact in facts],
                shown=shown,
                diary=render.diary_key(today_entry),
                core_ids=delivered,
                core_scope=active_scope,
                core_offsets=core_offsets,
            )
        )


def read_shown_claim_ids() -> frozenset[str]:
    state = read_session_state()
    return frozenset(state.shown) if state is not None else frozenset()


def add_shown_claim_ids(claim_ids: Sequence[str]) -> None:
    with STATE_LOCK:
        # No state yet is a first turn, and the hooks run before the block is
        # written: start from an empty baseline so the claim stays out of the next cue.
        state = read_session_state() or SessionState(known=[], shown=[], diary="")
        added = [
            claim_id
            for claim_id in claim_ids
            if claim_id and claim_id not in state.shown
        ]
        if added:
            write_session_state(replace(state, shown=state.shown + added))


def remove_shown_claim_ids(claim_ids: Sequence[str]) -> None:
    dropped = {claim_id for claim_id in claim_ids if claim_id}
    if not dropped:
        return
    with STATE_LOCK:
        state = read_session_state()
        if state is None:
            return
        remaining = [claim_id for claim_id in state.shown if claim_id not in dropped]
        if len(remaining) != len(state.shown):
            write_session_state(replace(state, shown=remaining))


def get_session_key() -> str:
    key = get_session_ownership_key()
    if key == _FALLBACK_KEY:
        return f"{_FALLBACK_KEY}:{_PROCESS_START}"
    return key


def read_json_object(path: str) -> dict[str, object] | None:
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def write_json_atomic(path: str, payload: dict[str, object]) -> None:
    """Write *payload* to *path* via an owner-only sibling temp file and a rename."""
    makedirs_owner_only(os.path.dirname(path))
    tmp_path = f"{path}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        write_text_owner_only(tmp_path, json.dumps(payload))
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def parse_offset_map(raw: object) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    cleaned = {
        key: value
        for key, value in raw.items()
        if isinstance(key, str) and is_valid_offset(value)
    }
    return cleaned or None


def is_valid_offset(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _merge_recalled_claim_ids(core_ids: list[str]) -> list[str]:
    """The core's claims plus whatever an earlier layer already showed.

    A recall on this turn ran before the block was written; writing `shown` from
    the core alone would offer that claim again, and a claim retired after being
    shown would lose its "Forget this claim" line.
    """
    shown = list(core_ids)
    state = read_session_state()
    if state is None:
        return shown
    shown.extend(claim_id for claim_id in state.shown if claim_id not in shown)
    return shown


def _parse_str_list(raw: object) -> list[str] | None:
    if not isinstance(raw, list):
        return None
    return [item for item in raw if isinstance(item, str)]
