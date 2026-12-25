"""Pruning one over-budget tool result, before a history is handed to a summarizer.

Every tool return is measured, and one past the budget is replaced by its head,
its tail and the path of the verbatim file holding the rest; no model is asked, so
the text cannot drift into a paraphrase. Writing that file is
`tool_result_pruner.py`'s.
"""

import json
import os
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from zrb.context.any_context import zrb_print
from zrb.llm.contracts.shared.turn_trace import is_trace_enabled, trace_event
from zrb.llm.engine.agent.common import safe_copy_result
from zrb.llm.engine.summarizer.tool_result_pruner import (
    SPILL_DIR_SUFFIX,
    is_pruned_tool_result,
    prune_tool_result_content,
    spill_filename,
    spill_tool_result,
    spilled_path_of,
    tool_result_spill_dir,
)
from zrb.util.cli.ansi import strip_ansi
from zrb.util.cli.style import stylize_warning

if TYPE_CHECKING:
    from zrb.llm.contracts.config.limiter import LLMLimiter
    from zrb.llm.contracts.types import ModelMessage
else:
    ModelMessage = Any

SUMMARY_PREFIX = "SUMMARY OF TOOL RESULT:"
"""Prefix of a result summarized by an older zrb; skipped, never produced."""

TRUNCATED_PREFIX = "TRUNCATED TOOL RESULT:"
"""Prefix of a result truncated by an older zrb; skipped, never produced."""


async def process_message_for_summarization(
    msg: ModelMessage,
    agent: Any,
    limiter: "LLMLimiter",
    message_threshold: int,
    insanity_threshold: int,
    *,
    session_name: str | None = None,
    history_dir: str | None = None,
) -> ModelMessage:
    """Replace every over-budget tool result in *msg* with a pruned copy.

    Pruning is deterministic: no model call, no paraphrase. The verbatim text
    goes to the conversation's tool-result directory and the replacement names
    that path, so the model can read what the summary left out. `agent` and
    `insanity_threshold` are unused, and stay in the signature for callers that
    pass them.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, ToolReturnPart

    if not isinstance(msg, ModelRequest):
        return msg
    new_parts = []
    msg_modified = False
    for p in msg.parts:
        if not isinstance(p, ToolReturnPart):
            new_parts.append(p)
            continue
        new_part, modified = await process_tool_return_part(
            p,
            agent,
            limiter,
            message_threshold,
            insanity_threshold,
            session_name=session_name,
            history_dir=history_dir,
        )
        new_parts.append(new_part)
        if modified:
            msg_modified = True
    if msg_modified:
        return replace(msg, parts=new_parts)
    return msg


async def process_tool_return_part(
    part: Any,
    agent: Any,
    limiter: "LLMLimiter",
    message_threshold: int,
    insanity_threshold: int,
    *,
    session_name: str | None = None,
    history_dir: str | None = None,
) -> tuple[Any, bool]:
    """Prune one over-budget tool result; return it and whether it changed.

    *message_threshold* is the token budget the result is held to. The head,
    the tail and the pointer to the verbatim text are all that replace it:
    asking a model to summarize the output here would put a paraphrase between
    the tool and the next reader, and the paraphrase is what drifts.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ToolApproved, ToolDenied

    original_content = getattr(part, "content", None)
    # Approval markers are skipped before the deepcopy: every history message is
    # walked on each summarizer pass, so no-op copies add up.
    if original_content is None or isinstance(
        original_content, (ToolDenied, ToolApproved)
    ):
        return part, False

    # ANSI escapes inflate the token count and pollute the text read back.
    content = strip_ansi(_content_as_text(safe_copy_result(original_content)))
    call_id = str(getattr(part, "tool_call_id", "") or "")
    if _is_condensed_result(content, call_id, session_name, history_dir):
        return part, False
    content_tokens = limiter.count_tokens(content)
    if content_tokens <= message_threshold:
        return part, False

    pruned = _prune_over_budget_result(
        content,
        content_tokens,
        limiter,
        message_threshold,
        call_id,
        session_name,
        history_dir,
    )
    return replace(part, content=pruned), True


def _is_condensed_result(
    content: str, call_id: str, session_name: str | None, history_dir: str | None
) -> bool:
    """Whether *content* is already a condensed result that must not be pruned again.

    A block this module wrote is recognised by its marker *and* by the spilled
    file it names, in this conversation's directory. The check does not depend
    on the threshold: a long pointer can make a genuine block larger than the
    budget, and reprocessing it would overwrite the verbatim file with the
    pruned retelling. Text alone is not enough, because a tool can echo a valid
    header before a large payload, so the file has to be there.
    """
    if is_pruned_tool_result(content):
        return _is_own_spill(
            spilled_path_of(content), call_id, session_name, history_dir
        )
    return content.startswith((SUMMARY_PREFIX, TRUNCATED_PREFIX))


def _prune_over_budget_result(
    content: str,
    content_tokens: int,
    limiter: "LLMLimiter",
    message_threshold: int,
    call_id: str,
    session_name: str | None,
    history_dir: str | None,
) -> str:
    zrb_print(
        stylize_warning(
            f"  Pruning fat tool result ({content_tokens} tokens, "
            f"threshold {message_threshold})..."
        ),
        plain=True,
    )
    spill_path = spill_tool_result(
        content,
        call_id=call_id,
        session_name=session_name,
        history_dir=history_dir,
    )
    pruned = prune_tool_result_content(
        content,
        limiter,
        message_threshold,
        spill_path=spill_path,
    )
    if is_trace_enabled():
        trace_event(
            "history_rewrite",
            rule="tool_result_pruner",
            tokens_before=content_tokens,
            tokens_after=limiter.count_tokens(pruned),
            threshold=message_threshold,
            spilled=bool(spill_path),
        )
    return pruned


def _is_own_spill(
    path: str | None,
    call_id: str,
    session_name: str | None,
    history_dir: str | None,
) -> bool:
    """Whether *path* is this call's own verbatim file.

    A block is trusted only when the file it names is the exact name this call
    would have written — the digest in the filename binds it to the call id —
    and it sits under the history root's tool-result directories. A block copied
    from another result, or a header a tool made up, fails here and is pruned.
    `realpath` on both sides so a platform's symlinked temp root does not make
    a real file look foreign.
    """
    if not path or not call_id:
        return False
    try:
        root = os.path.realpath(
            os.path.dirname(tool_result_spill_dir(session_name, history_dir))
        )
        actual = os.path.realpath(path)
    except OSError:
        return False
    directory = os.path.dirname(actual)
    # Any conversation's directory under this root counts, not only the current
    # name: renaming a conversation leaves the block pointing at the old one.
    return (
        os.path.isfile(actual)
        and os.path.basename(actual) == spill_filename(call_id)
        and directory.startswith(root + os.sep)
        and os.path.basename(directory).endswith(SPILL_DIR_SUFFIX)
    )


def _content_as_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    try:
        return json.dumps(content, default=str)
    except Exception:
        return str(content)
