"""Keeping what the model wrote when it never answered in the expected shape.

A structured answer is a tool call, and pydantic-ai retries a response that
comes back as plain text instead. That budget is finite, so a model that keeps
writing prose spends it and the whole turn fails — after the answer has already
been watched being written. Here the model's own last words are read back out
of the live history and kept as the answer: the screen has something, the voice
is left silent, and the turn is not thrown away.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.engine.agent.run.typing_aliases import History

_EXHAUSTED_RETRIES = "Exceeded maximum output retries"


def is_exhausted_output_retries(error: BaseException) -> bool:
    """Whether *error* is pydantic-ai giving up on the reply's shape."""
    # lazy: heavy third-party -- pydantic_ai
    from pydantic_ai.exceptions import UnexpectedModelBehavior

    return isinstance(error, UnexpectedModelBehavior) and _EXHAUSTED_RETRIES in str(
        error
    )


def last_written_text(history: "History | None") -> str:
    """What the model wrote in its final response, or `""` when it wrote none.

    Only the last response counts. Text an earlier response wrote before a tool
    call was progress before the work, and presenting a step as the answer is
    worse than saying the turn produced nothing.
    """
    if not history:
        return ""
    # lazy: heavy third-party -- pydantic_ai
    from pydantic_ai.messages import ModelResponse, TextPart

    last = next(
        (
            message
            for message in reversed(history)
            if isinstance(message, ModelResponse)
        ),
        None,
    )
    if last is None:
        return ""
    return "\n\n".join(
        part.content for part in last.parts if isinstance(part, TextPart)
    ).strip()


def reply_to_keep(error: BaseException, history: "History | None") -> str:
    """The answer to keep when *error* is the reply's own shape failing.

    `""` for every other failure, which stays a failure: a provider that is down
    or a tool that broke is not a reply written in the wrong shape, and keeping
    text for it would report the turn as answered.
    """
    if not is_exhausted_output_retries(error):
        return ""
    return last_written_text(history)
