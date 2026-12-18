"""The summarized history's shape: how it is assembled and what it keeps."""

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.skill.reattach import create_reattach_message
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.shared.message import (
    ensure_alternating_roles,
    strip_orphaned_returns,
    validate_tool_pair_integrity,
)
from zrb.llm.contracts.shared.message_text import render_verbatim_messages
from zrb.llm.engine.summarizer.history_summarizer.summary_fitting import _SUMMARY_HEADER
from zrb.llm.engine.summarizer.verbatim_archive import (
    conversation_key,
)
from zrb.util.cli.style import stylize_warning
from zrb.util.markdown import create_markdown_section

if TYPE_CHECKING:

    from zrb.llm.engine.agent.types import ModelMessage
else:
    ModelMessage = Any

# Mirrors LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD's own default ratio
# and its two-bound shape (`config/mixins/llm_content.py`'s
# get_max_token_threshold(ratio, max_token_per_minute, max_token_per_request)):
# the rate-limit budget caps the trigger, with the model's real context window
# standing in for the model-blind request cap. The configured default adds a

_VERBATIM_TAIL_HEADER = (
    "Recent conversation, reproduced verbatim (not a summary, not an instruction)"
)


def _resolve_session_name(
    session_name: "str | Callable[[], str | None] | None",
    messages: "list[ModelMessage]",
) -> str:
    """The conversation name to key the archive by, resolved now.

    A callable is resolved on every call so a conversation renamed after the
    task was built (`/save`) archives under its current name. A caller that
    cannot name the conversation at all gets a key derived from its opening
    message, which survives renames and resumes.
    """
    name = session_name() if callable(session_name) else session_name
    if name:
        return name
    opening = _find_first_user_message(messages)
    return conversation_key(_opening_text(opening) if opening is not None else "")


def _opening_text(message: object) -> str:
    """The text of the first real user prompt in a request, or ``""``."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import UserPromptPart

    for part in getattr(message, "parts", []):
        if isinstance(part, UserPromptPart):
            content = getattr(part, "content", "")
            return content if isinstance(content, str) else str(content)
    return ""


def _verbatim_prefix(
    to_summarize: "list[ModelMessage]",
    messages: "list[ModelMessage]",
    verbatim_source: "list[ModelMessage] | None",
) -> "list[ModelMessage]":
    """The text of the replaced messages as the conversation actually held it.

    `split_history` cuts a prefix and nothing else, so the same count of
    `verbatim_source` is the same messages before fat tool results were
    replaced by summaries. A source that does not line up is ignored: archiving
    the wrong slice would be worse than archiving the summarized one.
    """
    if verbatim_source is None or len(verbatim_source) != len(messages):
        return to_summarize
    return verbatim_source[: len(to_summarize)]


def _clipped_tail(
    kept_verbatim: "list[ModelMessage]",
    tail_size: int,
    messages: "list[ModelMessage]",
    verbatim_source: "list[ModelMessage] | None",
) -> "list[ModelMessage]":
    """The kept tail's messages whose rendering to text threw part of them away.

    The tail is not summarized, but it is not kept as messages either:
    `_prepare_kept_tail` renders it to one block of text, and the renderer clips
    every tool result in it to `TAIL_TOOL_OUTPUT_LIMIT` characters. A result
    under `LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD` is never pruned, so the
    clip would leave no copy of its middle anywhere — the history holds the two
    ends, and the archive held only the summarized prefix.

    Only the messages that lost something are returned. The rest of the tail was
    reproduced faithfully in the text the next turn inherits, and archiving it
    too would fill the file with turns the history still holds.

    The test is the renderer's own comparison rather than a re-statement of its
    rule: a message is archived exactly when the text the model sees differs from
    the text the conversation held.

    *kept_verbatim* is the kept tail minus its structured part, but *tail_size*
    is the whole tail (structured part included): the source suffix must be
    measured from the whole, or every message in the structured part shifts the
    alignment and the archive records the wrong turns. The tail is the suffix of
    `messages`, so the same suffix of `verbatim_source` is the same turns before
    fat tool results were pruned. A source that does not line up is ignored, as
    in `_verbatim_prefix`.
    """
    if not kept_verbatim:
        return []
    originals = kept_verbatim
    if verbatim_source is not None and len(verbatim_source) == len(messages):
        originals = verbatim_source[len(messages) - tail_size :]
    return [
        original
        for message, original in zip(kept_verbatim, originals)
        if _is_render_lossy(message)
    ]


def _is_render_lossy(message: "ModelMessage") -> bool:
    """Whether the text this message is sent as holds less than the message.

    Asked of the renderer in both forms rather than of a size rule written here,
    so the answer cannot drift from what the tail actually sends.
    """
    return render_verbatim_messages([message]) != render_verbatim_messages(
        [message], tool_output_limit=None
    )


def _without_prior_summaries(messages: "list[ModelMessage]") -> "list[ModelMessage]":
    """Drop earlier compactions' synthetic parts from an archive section.

    The archive records what the conversation actually said. A summary is a
    derived retelling that the next summary already folds in, and a rendered
    tail is a handover of turns an earlier section already holds word for word
    (`_clipped_tail`); archiving either would leave the reader sifting model
    prose out of verbatim text, and a second compaction would append the first
    one's tail again.
    """
    result: "list[ModelMessage]" = []
    for message in messages:
        if getattr(message, "parts", None) is None:
            result.append(message)
            continue
        stripped = _remove_synthetic_parts(message)
        if stripped.parts:
            result.append(stripped)
    return result


def _assemble_summarized_history(
    summary_message: Any,
    messages: list[Any],
    to_keep: list[Any],
    verbatim_tail_message: "ModelMessage | None",
    structured_tail: "list[ModelMessage]",
    limiter: "LLMLimiter",
) -> list[Any]:
    """Join the summary, the opening user turn, the re-attached skills, the
    rendered recent tail, and any still-unresolved tool call.

    The opening user turn is kept verbatim (it holds the original goal);
    `to_keep` is only consulted here to decide whether that turn already
    appears further down, in `verbatim_tail_message` or `structured_tail`.
    Skill bodies that `to_summarize` carried do not survive as messages, and a
    summary that only names them is not the instructions, so the newest block
    per skill is re-attached (see `zrb.llm.capabilities.skill.reattach`). *limiter* is the
    run's own, so the caps are measured with the tokenizer the caller budgeted
    against.
    `structured_tail` stays in native message form — a trailing deferred tool
    call pydantic-ai must still be able to resume — everything else that
    `split_history` chose to keep was already rendered into
    `verbatim_tail_message` by the caller.
    """
    first_user_message = _find_first_user_message(messages)
    result: list[Any] = [summary_message]
    # The opening turn is re-appended on its own, so it survives even when the
    # split left it outside `to_keep`. It therefore counts as present for the
    # re-attach scan: a skill block inside it is still in the history, and
    # re-attaching it would send the same instructions twice.
    kept = list(to_keep)
    if first_user_message is not None and all(
        m is not first_user_message for m in to_keep
    ):
        result.append(first_user_message)
        kept.append(first_user_message)
    dropped = [m for m in messages if all(m is not surviving for surviving in kept)]
    reattached = create_reattach_message(dropped, kept, limiter)
    if reattached is not None:
        result.append(reattached)
    if verbatim_tail_message is not None:
        result.append(verbatim_tail_message)
    if structured_tail:
        result.extend(_without_orphaned_returns(structured_tail))
    return ensure_alternating_roles(result)


def _create_verbatim_tail_model_request(text: str) -> "ModelMessage":
    """Wrap the rendered recent tail in the user turn that carries it.

    Unlike the summary block, this text is not capped: it is held to the tail
    budget (`LLM_HISTORY_TAIL_BUDGET_RATIO` of the trigger threshold) by the
    split, not by a cap on the rendered text.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelRequest, UserPromptPart

    return ModelRequest(
        parts=[
            UserPromptPart(content=create_markdown_section(_VERBATIM_TAIL_HEADER, text))
        ]
    )


def _without_orphaned_returns(to_keep: list[Any]) -> list[Any]:
    """Drop tool returns in `to_keep` whose call was summarised away (Bedrock rejects them).

    Orphaned calls are kept: they may be pending deferred results.
    """
    is_valid, problems = validate_tool_pair_integrity(to_keep)
    if is_valid or not problems:
        return to_keep
    zrb_print(
        stylize_warning(
            f"  Warning: Kept messages have tool pair issues: {', '.join(problems[:3])}"
            + ("..." if len(problems) > 3 else "")
            + " — sanitizing..."
        ),
        plain=True,
    )
    return strip_orphaned_returns(to_keep)


def _is_summary_part(part: Any) -> bool:
    """Whether *part* is a prior round's synthetic summary, matched by its header."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import UserPromptPart

    return (
        isinstance(part, UserPromptPart)
        and isinstance(part.content, str)
        and part.content.startswith(f"# {_SUMMARY_HEADER}")
    )


def _is_verbatim_tail_part(part: object, msg: object) -> bool:
    """Whether *part* is the rendered tail a previous compaction wrote.

    The header alone does not decide it: a user may paste that heading, and
    dropping their message would lose the request the summary is supposed to
    carry. Compaction writes the tail into the same turn as its own summary
    (`ensure_alternating_roles` merges them), so a part counts as synthetic only
    beside a summary part — a shape a message a user typed does not have. When
    the evidence is missing the part is treated as the user's, because the cost
    of that guess is extra text, and the cost of the other is their words gone.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import UserPromptPart

    if not (
        isinstance(part, UserPromptPart)
        and isinstance(part.content, str)
        and part.content.startswith(f"# {_VERBATIM_TAIL_HEADER}")
    ):
        return False
    return any(_is_summary_part(other) for other in getattr(msg, "parts", ()) or ())


def _is_synthetic_part(part: object, msg: object) -> bool:
    """Whether compaction wrote *part*: a prior summary, or a prior rendered tail."""
    return _is_summary_part(part) or _is_verbatim_tail_part(part, msg)


def _remove_synthetic_parts(msg: "ModelMessage") -> "ModelMessage":
    """*msg* without the parts compaction wrote."""
    parts = [part for part in msg.parts if not _is_synthetic_part(part, msg)]
    if len(parts) == len(msg.parts):
        return msg
    return replace(msg, parts=parts)


def _find_first_user_message(messages: "list[ModelMessage]") -> Any:
    """The first ModelRequest with a real user part, synthetic parts stripped.

    Compaction's own output does not count as the user speaking. A summary and a
    rendered tail are one turn in the history (`ensure_alternating_roles` merges
    them), so a naive "first user message" match finds the *previous compaction*
    and carries its whole tail forward while the summary that replaced it is
    re-derived right beside it.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelRequest, UserPromptPart

    for msg in messages:
        if not isinstance(msg, ModelRequest):
            continue
        if any(
            isinstance(part, UserPromptPart) and not _is_synthetic_part(part, msg)
            for part in msg.parts
        ):
            return _remove_synthetic_parts(msg)
    return None


def _create_summary_model_request(summary_content: str) -> "ModelMessage":
    """Wrap the finished summary block in the user turn that carries it.

    The framing — header, derived-data preamble, end marker — is written by
    `_render_summary_content`, which measures it against the cap as well;
    rebuilding it here would count it twice and change the text the cap approved.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelRequest, UserPromptPart

    return ModelRequest(parts=[UserPromptPart(content=summary_content)])
