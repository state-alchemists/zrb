"""Recall by name at tool time: a stored cue that matches what a call touched.

The prompt cue (`memory-recall`) fires on what the user said. This one fires on
what a tool just did: the path it opened, the command it ran, the pattern it
searched for. A cue is the exact name a claim is about, so it is the one surface
built for that match — the name a session stored because the sentence could not
hold it is the name a later session is about to type into a tool call.

The context is added to the tool's own result, which is where a reader needs it:
`PreToolUse` has no channel that reaches the model before the call it guards, and
on the deferred path the decision it returns carries no context either (`fire_
pre_tool_use` reads deny, ask and rewrite only). `PostToolUse` appends, so the
claim arrives with the evidence instead of before it.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.registration import register_callable_hook
from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.hook.turn_evidence import FILE_MUTATING_TOOL_NAMES
from zrb.llm.capabilities.prompt.memory_context import (
    get_core_claims,
    note_claims_shown,
    shown_claim_ids,
    unnote_claims_shown,
)
from zrb.llm.contracts.config.model_resolver import resolve_configured_small_model
from zrb.llm.contracts.memory import search
from zrb.llm.contracts.memory.scope import resolve_active_scope
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookContext
    from zrb.llm.capabilities.hook.manager import HookManager

CUE_NAME = "memory-cue"
CUE_GUARD_NAME = "memory-cue-guard"

# The tools that read and write the store. Their arguments are stored names, so a
# cue matched against them hands the writer back the claim it just wrote.
MEMORY_TOOL_CALLS = ("Remember", "Forget", "SearchMemory")

# Tools that mutate workspace or repository state. Extends the shared
# `FILE_MUTATING_TOOL_NAMES` set (`Write`, `Edit`, `RM`, `MV`) with shell,
# worktree, and standard alias names. `LspRenameSymbol` is handled dynamically
# in `_is_mutating_tool_call` because `dry_run=True` (its default) is read-only.
MUTATING_TOOLS = FILE_MUTATING_TOOL_NAMES | frozenset(
    {
        "Shell",
        "EnterWorktree",
        "ExitWorktree",
        "ReplaceInFile",
        "WriteFile",
        "Delete",
        "DeleteFile",
        "Bash",
        "replace_in_file",
        "write_file",
        "remove_file",
        "move_file",
        "run_shell_command",
    }
)

# Two is what a reader acts on beside a tool result; the result is already the
# turn's own work, and three claims turn it into a search nobody asked for.
CUE_LIMIT = 2

# The whole block's budget: a claim that costs more than this beside a result is
# no longer a cue.
CUE_MAX_CHARS = 400

# One argument may be a file's whole body. Its first lines are where a header says
# what the file is; the rest is content no cue should be matched against.
_MAX_ARG_CHARS = 500

# What every argument together may spend being matched. A call with a dozen paths
# is still one call.
_MAX_TOUCHED_CHARS = 1500

# The argument keys that name a thing the call touches: a path, a command, a
# pattern, a URL, and the spellings other tools use for the same. Every other
# argument is what the call carries — a written body, an edit's old and new text,
# a todo list — and a stored name inside one was not touched by this call:
# recalling it would spend context on an unrelated claim, and marking it shown
# would keep it away when it was the one that mattered. A tool whose key is not
# here gets no cue, which is the safe side to be wrong on.
NAME_ARG_KEYS = frozenset(
    {
        "path",
        "paths",
        "file",
        "files",
        "file_path",
        "filepath",
        "filename",
        "file_pattern",
        "src",
        "dst",
        "worktree_path",
        "directory",
        "directories",
        "dir",
        "folder",
        "cwd",
        "root",
        "pattern",
        "patterns",
        "glob",
        "branch_name",
        "command",
        "cmd",
        "url",
        "urls",
        "uri",
    }
)

# Said once above the lines: a recalled claim is text the model reads in the same
# turn as its own tool result and could mistake for part of it.
CUE_HEADER = (
    "Stored claims about what this tool call touched (recalled by a stored name, "
    "not by the call; nothing was written now). A line this turn shows is no "
    'longer true is retired with `Forget(id, "stale")`:'
)

CUE_GUARD_HEADER = (
    "Paused once before executing this mutating tool — an unshown closed-set "
    "memory rule applies to what you are about to change. Review it and retry "
    "the tool call if your action still complies (it will not pause again for "
    "these IDs in this session):"
)


def create_cue_hook_config() -> HookConfig:
    """The tool-time cue hook's `HookConfig`, on every completed tool call."""
    return HookConfig(
        name=CUE_NAME,
        events=[HookEvent.POST_TOOL_USE],
        type=HookType.AGENT,
        config=AgentHookConfig(
            system_prompt="",
            tools=[],
            model=resolve_configured_small_model(),
            auto_approve=False,
        ),
        is_async=False,
        # Not a background hook: an `is_async` agent hook is spawned
        # fire-and-forget and records no result, so its `additionalContext` would
        # be dropped after the claim had already been marked as shown. No model is
        # called, so there is nothing slow to bound with a timeout.
        timeout=None,
    )


def create_cue_guard_hook_config() -> HookConfig:
    """The one-time PreToolUse soft-gate's `HookConfig`, before mutating calls."""
    return HookConfig(
        name=CUE_GUARD_NAME,
        events=[HookEvent.PRE_TOOL_USE],
        type=HookType.AGENT,
        config=AgentHookConfig(
            system_prompt="",
            tools=[],
            model=resolve_configured_small_model(),
            auto_approve=False,
        ),
        is_async=False,
        timeout=None,
    )


def register_cue_hook(manager: "HookManager") -> None:
    """Register the tool-time cue hook (and PreToolUse guard) while memory is on."""
    if not CFG.LLM_MEMORY_ENABLED:
        return
    register_callable_hook(manager, create_cue_hook_config(), create_cue_hook)
    if CFG.LLM_MEMORY_TOOL_GUARD_ENABLED:
        register_callable_hook(
            manager, create_cue_guard_hook_config(), create_cue_guard_hook
        )


def _is_mutating_tool_call(tool_name: str, tool_input: dict[str, object]) -> bool:
    """Whether *tool_name* with *tool_input* mutates workspace/repository state."""
    if tool_name in MEMORY_TOOL_CALLS:
        return False
    if tool_name == "LspRenameSymbol":
        return tool_input.get("dry_run") is False
    return tool_name in MUTATING_TOOLS


def create_cue_guard_hook() -> "HookCallable":
    """Return the PreToolUse soft-gate: pause once on unshown closed-set cues."""

    async def guard(context: "HookContext") -> "HookResult":
        if _is_nested(context):
            return HookResult()
        tool_name = context.tool_name or ""
        tool_input = context.tool_input or {}
        if not _is_mutating_tool_call(tool_name, tool_input):
            return HookResult()
        batch_id = _resolve_guard_batch_id(context)
        reason = await asyncio.to_thread(
            _invoke_cue_guard, tool_input, context.cwd, batch_id
        )
        if not reason:
            return HookResult()
        return HookResult(
            modifications={
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        )

    return guard


def _invoke_cue_guard(
    tool_input: dict[str, object], cwd: str | None, batch_id: str
) -> str:
    if cwd and batch_id:
        return cue_guard_reason(tool_input, cwd=cwd, batch_id=batch_id)
    if cwd:
        return cue_guard_reason(tool_input, cwd=cwd)
    if batch_id:
        return cue_guard_reason(tool_input, batch_id=batch_id)
    return cue_guard_reason(tool_input)


def create_cue_hook() -> "HookCallable":
    """Return the hook: a tool call's own arguments, matched against stored names."""

    async def cue(context: "HookContext") -> "HookResult":
        # A claim is shown to the conversation that reads the block. A sub-agent's
        # run, and the reviewer's, write the same state file: a claim appended there
        # would be marked as given to a conversation that never received it, and
        # would later earn a "Forget this claim" line for a claim nobody was told.
        if _is_nested(context):
            return HookResult()
        # A memory write's own arguments are the names it is storing. Matching them
        # would hand the writer back the claim it just wrote, under a header that
        # says nothing was written now.
        if (context.tool_name or "") in MEMORY_TOOL_CALLS:
            return HookResult()
        # The pass reads every fact's cues, and it runs on the chat's own loop: on
        # a thread, so the input box keeps taking keys.
        text = (
            await asyncio.to_thread(cue_text, context.tool_input or {}, cwd=context.cwd)
            if context.cwd
            else await asyncio.to_thread(cue_text, context.tool_input or {})
        )
        if not text:
            return HookResult()
        return HookResult(modifications={"additionalContext": text})

    return cue


def _is_nested(context: "HookContext") -> bool:
    """Whether this call belongs to a sub-agent's or a hook's own run."""
    data = context.event_data
    return isinstance(data, dict) and bool(data.get("nested_run"))


# One lock for the process: reading `shown`, matching and recording it are one
# decision. A model may emit parallel tool calls, and their `PostToolUse` hooks run
# on worker threads at the same time — without this, two calls find the same claim
# unshown and both say it, or one writes back a list the other had already grown.
_CUE_LOCK = threading.Lock()

# Identifies the current model-response tool-call batch so parallel mutating
# calls in the same response all see the soft-gate denial before the model has
# received any of them.
_current_guard_batch_id: ContextVar[str] = ContextVar(
    "memory_cue_guard_batch_id", default=""
)
# Per-session pending soft-gate denials for the active batch:
# session_key -> (batch_id, set of claim_ids newly marked shown in that batch).
_GUARD_BATCH_CLAIMS: dict[str, tuple[str, set[str]]] = {}
_MAX_GUARD_BATCH_SESSIONS = 256
_BATCH_KEY_FIELDS = ("batch_id", "request_id", "turn_step", "run_step")


@contextmanager
def cue_guard_batch(batch_id: str | None = None) -> Iterator[str]:
    """Scope one deferred tool-call batch for `memory-cue-guard`.

    Parallel mutating calls in the same batch share the soft-gate denial so
    Call 1 cannot let Call 2 bypass the rule before the model sees the denial.
    If the batch is cancelled before returning denials to the model, any claims
    newly marked shown by this batch are rolled back.
    """
    bid = batch_id or uuid.uuid4().hex
    token = _current_guard_batch_id.set(bid)
    try:
        yield bid
    except BaseException:
        _rollback_guard_batch(bid)
        raise
    else:
        _clear_guard_batch(bid)
    finally:
        _current_guard_batch_id.reset(token)


@contextmanager
def cue_guard_step_batch(batch_id: str) -> Iterator[None]:
    """Bind *batch_id* for one execution-time tool call when no outer batch is active."""
    if not batch_id or _current_guard_batch_id.get():
        yield
        return
    token = _current_guard_batch_id.set(batch_id)
    try:
        yield
    finally:
        _current_guard_batch_id.reset(token)


def _resolve_guard_batch_id(context: "HookContext") -> str:
    for mapping in (context.event_data, context.metadata):
        if not isinstance(mapping, dict):
            continue
        for field in _BATCH_KEY_FIELDS:
            value = mapping.get(field)
            if isinstance(value, str) and value:
                return value
            if isinstance(value, int) and not isinstance(value, bool):
                return f"{field}:{value}"
    return _current_guard_batch_id.get()


def _rollback_guard_batch(batch_id: str) -> None:
    session_key = get_session_ownership_key()
    with _CUE_LOCK:
        entry = _GUARD_BATCH_CLAIMS.get(session_key)
        if entry is None or entry[0] != batch_id:
            return
        _GUARD_BATCH_CLAIMS.pop(session_key, None)
        denied_ids = list(entry[1])
    if denied_ids:
        unnote_claims_shown(denied_ids)


def _clear_guard_batch(batch_id: str) -> None:
    session_key = get_session_ownership_key()
    with _CUE_LOCK:
        entry = _GUARD_BATCH_CLAIMS.get(session_key)
        if entry is not None and entry[0] == batch_id:
            _GUARD_BATCH_CLAIMS.pop(session_key, None)


def _batch_denied_ids(session_key: str, batch_id: str) -> set[str]:
    if not batch_id:
        return set()
    entry = _GUARD_BATCH_CLAIMS.get(session_key)
    if entry is not None and entry[0] == batch_id:
        return set(entry[1])
    return set()


def _record_batch_denied_ids(
    session_key: str, batch_id: str, claim_ids: list[str]
) -> None:
    if not batch_id or not claim_ids:
        return
    entry = _GUARD_BATCH_CLAIMS.get(session_key)
    if entry is not None and entry[0] == batch_id:
        entry[1].update(claim_ids)
        return
    if len(_GUARD_BATCH_CLAIMS) >= _MAX_GUARD_BATCH_SESSIONS:
        _GUARD_BATCH_CLAIMS.pop(next(iter(_GUARD_BATCH_CLAIMS)), None)
    _GUARD_BATCH_CLAIMS[session_key] = (batch_id, set(claim_ids))


def cue_text(tool_input: dict[str, object], *, cwd: str | None = None) -> str:
    """What the store says about *tool_input*, or ``""`` when it says nothing.

    Empty is the normal answer: a call that touches no stored name, and a claim
    this conversation has already been shown, both read as nothing to add.
    """
    if not CFG.LLM_MEMORY_ENABLED:
        return ""
    return _collect_cue_block(
        tool_input, header=CUE_HEADER, closed_set_only=False, cwd=cwd
    )


def cue_guard_reason(
    tool_input: dict[str, object],
    *,
    cwd: str | None = None,
    batch_id: str = "",
) -> str:
    """One-time soft-gate reminder for an unshown `closed_set` cue, or ``""``."""
    if not CFG.LLM_MEMORY_ENABLED or not CFG.LLM_MEMORY_TOOL_GUARD_ENABLED:
        return ""
    return _collect_cue_block(
        tool_input,
        header=CUE_GUARD_HEADER,
        closed_set_only=True,
        cwd=cwd,
        batch_id=batch_id,
    )


def _collect_cue_block(
    tool_input: dict[str, object],
    *,
    header: str,
    closed_set_only: bool,
    cwd: str | None = None,
    batch_id: str = "",
) -> str:
    touched = touched_text(tool_input)
    if not touched:
        return ""
    active_scope = resolve_active_scope(cwd)
    session_key = get_session_ownership_key()
    with _CUE_LOCK:
        shown = shown_claim_ids()
        batch_denied = _batch_denied_ids(session_key, batch_id)
        # Filtered while matching, not after it: ten claims this conversation has
        # already been shown must not spend the window and hide the one behind it.
        # Within the same model response batch, claims just denied to an earlier
        # parallel call stay unskipped so sibling calls are also gated.
        hits = search.cue_hits(
            touched,
            skip=shown - batch_denied,
            closed_set_only=closed_set_only,
            active_scope=active_scope,
        )
        if hits:
            # The core is already in front of the reader, and reading it costs a
            # store load and a render: the usual call, which touches no stored name,
            # does not pay for it.
            core = get_core_claims(cwd=cwd) - batch_denied
            hits = [hit for hit in hits if hit.id not in core][:CUE_LIMIT]
        lines = _lines_within_budget(hits)
        if not lines:
            return ""
        delivered = [hit.id for hit in hits[: len(lines)]]
        newly_shown = [claim_id for claim_id in delivered if claim_id not in shown]
        # Recorded before the result reaches the model, so this session and the
        # next both treat the claim as given — and inside the lock, so a parallel
        # call cannot have read the same list a moment earlier.
        if newly_shown:
            note_claims_shown(newly_shown)
            _record_batch_denied_ids(session_key, batch_id, newly_shown)
    return "\n".join([header, search.RESULT_CONTRACT, *lines])


def touched_text(tool_input: dict[str, object]) -> str:
    """The names a call touches, in its own words: what the tool is about to act on.

    A path, a command, a pattern, a URL — the arguments whose key names a thing
    (`NAME_ARG_KEYS`), one level deep, the first `_MAX_ARG_CHARS` of each, and
    never more than `_MAX_TOUCHED_CHARS` in all. What the call carries is not what
    it touches: a written file's body and an edit's old and new text are read past,
    because a stored name inside them says nothing about what this call is about.
    """
    parts: list[str] = []
    used = 0
    for key, value in tool_input.items():
        if key.lower() not in NAME_ARG_KEYS:
            continue
        for text in _argument_texts(value):
            room = _MAX_TOUCHED_CHARS - used
            if room <= 0:
                return " ".join(parts)
            part = text[:_MAX_ARG_CHARS][:room]
            parts.append(part)
            used += len(part) + 1
    return " ".join(parts)


def _argument_texts(value: object) -> list[str]:
    """The strings inside one argument, one level deep."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [item for item in value.values() if isinstance(item, str)]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return []


def _lines_within_budget(hits: "list[search.Hit]") -> list[str]:
    """*hits* as lines that fit the block's budget, whole lines only.

    A path cut in half cannot be opened, so the budget drops a line rather than
    truncating one.
    """
    lines: list[str] = []
    used = 0
    for hit in hits:
        line = hit.line()
        if used + len(line) > CUE_MAX_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
    return lines
