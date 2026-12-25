"""The summarized history's shape: how it is assembled and what it keeps."""

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.skill.reattach import (
    REATTACH_HEADER,
    create_reattach_message,
)
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.shared.message import (
    ensure_alternating_roles,
    strip_orphaned_returns,
    validate_tool_pair_integrity,
)
from zrb.llm.contracts.shared.message_text import render_verbatim_messages
from zrb.llm.contracts.util.history_text import format_multimodal_item
from zrb.llm.contracts.util.synthetic_part import (
    VERBATIM_TAIL_HEADER,
    is_synthetic_user_part,
)
from zrb.llm.engine.summarizer.verbatim_archive import (
    conversation_key,
)
from zrb.util.cli.style import stylize_warning
from zrb.util.markdown import create_markdown_section

if TYPE_CHECKING:

    from zrb.llm.contracts.types import ModelMessage, ModelRequest, UserPromptPart
else:
    ModelMessage = Any

# The header the leaf matches a rendered tail by; named here for the tail this
# module writes.
_VERBATIM_TAIL_HEADER = VERBATIM_TAIL_HEADER


def resolve_session_name(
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
    found = _find_opening(messages)
    return conversation_key(_prompt_text(found[1]) if found is not None else "")


def assemble_summarized_history(
    summary_message: Any,
    messages: list[Any],
    to_keep: list[Any],
    verbatim_tail_message: "ModelMessage | None",
    structured_tail: "list[ModelMessage]",
    limiter: "LLMLimiter",
) -> list[Any]:
    """Join the summary, the opening user turn, the re-attached skills, the
    rendered recent tail, and any still-unresolved tool call.

    The opening user turn holds the original goal and is kept as the session's
    first genuine prompt alone (see `_opening_turn`); `to_keep` only
    decides whether that turn already appears further down.
    Skill bodies the summarized messages carried do not survive as messages, so
    the newest block per skill is re-attached (see
    `zrb.llm.capabilities.skill.reattach`), measured with the run's own
    *limiter*. `structured_tail` stays in native message form, because a
    trailing deferred tool call must stay resumable; the rest of the kept
    messages were rendered into `verbatim_tail_message` by the caller.
    """
    opening = _find_opening(messages)
    result: list[Any] = [summary_message]
    # The opening turn is re-appended on its own, so it survives even when the
    # split left it outside `to_keep`. It therefore counts as present for the
    # re-attach scan: a skill block inside it is still in the history, and
    # re-attaching it would send the same instructions twice. Only the reduced
    # opening is present, though: a skill block in a prompt the reduction left
    # out (an earlier compaction's merged turns) is dropped like any other, so
    # it is eligible for re-attachment.
    kept = list(to_keep)
    if opening is not None and all(m is not opening[0] for m in to_keep):
        opening_turn = _opening_turn(*opening)
        result.append(opening_turn)
        kept.append(opening_turn)
    dropped = [m for m in messages if all(m is not surviving for surviving in kept)]
    reattached = create_reattach_message(dropped, kept, limiter)
    if reattached is not None:
        result.append(reattached)
    if verbatim_tail_message is not None:
        result.append(verbatim_tail_message)
    if structured_tail:
        result.extend(_without_orphaned_returns(structured_tail))
    return ensure_alternating_roles(result)


def create_summary_model_request(summary_content: str) -> "ModelMessage":
    """Wrap the finished summary block in the user turn that carries it.

    The framing — header, derived-data preamble, end marker — is written by
    `render_summary_content`, which measures it against the cap as well;
    rebuilding it here would count it twice and change the text the cap approved.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, UserPromptPart

    return ModelRequest(parts=[UserPromptPart(content=summary_content)])


def create_verbatim_tail_model_request(text: str) -> "ModelMessage":
    """Wrap the rendered recent tail in the user turn that carries it.

    Unlike the summary block, this text is not capped: it is held to the tail
    budget (`LLM_HISTORY_TAIL_BUDGET_RATIO` of the trigger threshold) by the
    split, not by a cap on the rendered text.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, UserPromptPart

    return ModelRequest(
        parts=[
            UserPromptPart(content=create_markdown_section(_VERBATIM_TAIL_HEADER, text))
        ]
    )


def verbatim_prefix(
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


def clipped_tail(
    kept_verbatim: "list[ModelMessage]",
    tail_size: int,
    messages: "list[ModelMessage]",
    verbatim_source: "list[ModelMessage] | None",
) -> "list[ModelMessage]":
    """The kept tail's messages whose rendering to text threw part of them away.

    The tail is not summarized, but it is not kept as messages either:
    `create_compaction_split` renders it to one block of text, and the renderer clips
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
    in `verbatim_prefix`.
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


def without_prior_summaries(messages: "list[ModelMessage]") -> "list[ModelMessage]":
    """Drop earlier compactions' synthetic parts from an archive section.

    The archive records what the conversation actually said. A summary is a
    derived retelling that the next summary already folds in, and a rendered
    tail is a handover of turns an earlier section already holds word for word
    (`clipped_tail`); archiving either would leave the reader sifting model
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


def _prompt_text(part: object) -> str:
    """The text of a user-prompt part's content, or ``""``."""
    content = getattr(part, "content", "")
    return content if isinstance(content, str) else str(content)


def _find_opening(
    messages: "list[ModelMessage]",
) -> "tuple[ModelRequest, UserPromptPart] | None":
    """The first request holding a genuine user prompt, and that prompt part.

    Genuine means the user's own words: not a summary or rendered tail a
    compaction wrote (`is_synthetic_user_part`), and not the skill turn a
    compaction re-attached (`REATTACH_HEADER`) — a turn the summary may have
    left as the first thing in the message.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, UserPromptPart

    for msg in messages:
        if not isinstance(msg, ModelRequest):
            continue
        for part in msg.parts:
            if (
                isinstance(part, UserPromptPart)
                and not is_synthetic_user_part(part, msg)
                and not _is_reattach_part(part)
            ):
                return msg, part
    return None


def _opening_turn(msg: "ModelRequest", part: "UserPromptPart") -> "ModelRequest":
    """The session's opening turn: *msg* cut down to its genuine prompt *part*.

    Compaction's own output does not count as the user speaking. A summary and a
    rendered tail are one turn in the history (`ensure_alternating_roles` merges
    them), so a naive "first user message" match finds the *previous compaction*
    and carries its whole tail forward while the summary that replaced it is
    re-derived right beside it.

    The turns that follow are merged into the same message too: the prompts the
    user typed after a compaction (each with its recall and live-context block),
    the skills it re-attached. Stripping only the synthetic parts would carry
    all of those forward and add the next compaction's on top, so the opening
    grew on every compaction and every later request re-read it. The opening is
    the first genuine prompt alone, as it was typed before any compaction; the
    later prompts are in the summary and the tail, and the skills in dropped
    prompts are re-attached from the messages that held them.

    Binary and URL attachments in that prompt are reduced to the same one-line
    placeholders the tail and the summarizer read (`format_multimodal_item`): a
    screenshot costs the same tokens in every later request, and its words are
    what the goal is.
    """
    return replace(msg, parts=[_without_attachments(part)])


def _is_reattach_part(part: object) -> bool:
    """Whether *part* is the skill turn a compaction re-attached."""
    return _prompt_text(part).startswith(f"# {REATTACH_HEADER}")


def _without_attachments(part: "UserPromptPart") -> "UserPromptPart":
    """*part* with each non-text item of its content named instead of carried."""
    content = getattr(part, "content", None)
    if isinstance(content, str) or not isinstance(content, Sequence):
        return part
    rendered = "\n\n".join(format_multimodal_item(item) for item in content)
    return replace(part, content=rendered)


def _is_render_lossy(message: "ModelMessage") -> bool:
    """Whether the text this message is sent as holds less than the message.

    Asked of the renderer in both forms rather than of a size rule written here,
    so the answer cannot drift from what the tail actually sends.
    """
    return render_verbatim_messages([message]) != render_verbatim_messages(
        [message], tool_output_limit=None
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


def _remove_synthetic_parts(msg: "ModelMessage") -> "ModelMessage":
    """*msg* without the parts compaction wrote."""
    parts = [part for part in msg.parts if not is_synthetic_user_part(part, msg)]
    if len(parts) == len(msg.parts):
        return msg
    return replace(msg, parts=parts)
