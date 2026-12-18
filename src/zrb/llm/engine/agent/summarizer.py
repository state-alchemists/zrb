"""Building the agents that summarize: one for a conversation, one for a message.

Each is a plain `create_agent` with a prompt from `prompt_text`, and nothing
more. The conversation's summarizer runs on the conversation's own model,
because it forks the conversation's last request and a cache belongs to one
model; the message summarizer runs on the small model. Fitting the summary back
into its cap is `engine/summarizer`'s.
"""

from typing import TYPE_CHECKING

from zrb.llm.contracts.config.model_resolver import (
    resolve_configured_model,
    resolve_configured_small_model,
)
from zrb.llm.contracts.shared.agent_state import get_current_model
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.engine.agent.common import create_agent

if TYPE_CHECKING:
    from pydantic_ai import Agent
    from pydantic_ai.models import Model

    from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot


#: Added to the refusal of a tool call a forked summarizer makes: the turn's
#: tools are on the wire for the cache, and it holds none of them.
_FORKED_SUMMARY_REMINDER = (
    "You may call no tool. Your one task is to write the <state_snapshot> block "
    "the last user message asks for; answer with it and nothing else."
)


def create_summarizer_agent(
    model: "str | None | Model" = None,
    system_prompt: str | None = None,
) -> "Agent[None, str]":
    effective_system_prompt = system_prompt or get_prompt("conversational_summarizer")
    final_model = resolve_configured_small_model(model)
    # Already resolved here; resolve_model=False avoids resolving twice
    # inside create_agent.
    return create_agent(
        model=final_model,
        system_prompt=effective_system_prompt,
        resolve_model=False,
    )


def create_conversational_summarizer_agent(
    model: "str | None | Model" = None,
    system_prompt: str | None = None,
) -> "Agent[None, str]":
    """The conversation's summarizer, on the conversation's model: the run's
    (`/model` included), else `LLM_MODEL`."""
    return create_agent(
        model=resolve_configured_model(model or get_current_model()),
        system_prompt=system_prompt or get_prompt("conversational_summarizer"),
        resolve_model=False,
    )


def create_message_summarizer_agent(
    model: "str | None | Model" = None,
    system_prompt: str | None = None,
) -> "Agent[None, str]":
    effective_system_prompt = system_prompt or get_prompt("message_summarizer")
    return create_summarizer_agent(
        model=model,
        system_prompt=effective_system_prompt,
    )


def create_forked_summarizer_agent(
    snapshot: "RequestSnapshot", model: "str | Model"
) -> "Agent[None, str]":
    """A summarizer that continues *snapshot* instead of reading a quoted history.

    It sends the conversation's own system prompt, tools and messages, so the
    provider reads them from its cache, and it has no system prompt
    of its own: its task is the user message `forked_summary_task` writes. It
    holds no tools, so a call to one of the conversation's is refused.
    """
    # lazy: heavy third-party — the fork is a pydantic-ai capability.
    from zrb.llm.contracts.shared.request_snapshot import ForkRequest

    return create_agent(
        model=model,
        system_prompt="",
        capabilities=[ForkRequest(snapshot, _FORKED_SUMMARY_REMINDER)],
        resolve_model=False,
    )


def forked_summary_task() -> str:
    """What a forked summarizer is asked: the compaction preface, then the
    summarizer's own instructions, which it would otherwise hold as its system
    prompt."""
    return (
        f"{get_prompt('conversational_summarizer_fork')}\n\n"
        f"{get_prompt('conversational_summarizer')}"
    )
