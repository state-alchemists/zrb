"""An agent hook that wraps up before its budget ends instead of being cancelled.

A hook's `timeout` is a cancel: whatever the run had decided but not yet written
is gone, and the next run starts from nothing. A model that explores for as long
as it is allowed (a lookup, then another, then a write per round) reaches that
cancel on a slow model and on a long transcript alike. This capability moves the
end of the run in front of the cancel, in two steps, by taking tools away rather
than by asking:

* **Wrap up.** Lookups (tools tagged `READ`) are no longer offered, so the next
  round can only write what the run has already decided, or answer.
* **Stop.** No tool is offered, so the next response is the answer.

A step is reached by the clock (a share of the hook's own `timeout`, read from
`hook_deadline`) or by the round count, whichever comes first: a fast model in a
loop spends tokens long before it spends time. Each step also tells the model
why its tools changed, in the one request that carries the change, so the cached
prompt in front of it is not rewritten.

Imported only where an agent is built: it loads pydantic-ai.
"""

from __future__ import annotations

from dataclasses import replace

from pydantic_ai import RunContext
from pydantic_ai.capabilities.abstract import AbstractCapability
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext

from zrb.llm.capabilities.hook.execution.hook_deadline import HookDeadline
from zrb.llm.capabilities.permission.capability import CAPABILITY_ATTR, Capability

# Shares of the budget at which a step begins. The stop leaves a fifth of it for
# the answer's own request, which a slow model can take ten seconds to serve.
WRAP_UP_AT = 0.6
STOP_AT = 0.8

# The round (a model request, counted from 1) at which each step begins when the
# clock has not got there first. Measured on the memory reviewer: seven in ten
# runs finish in five rounds or fewer and nine in ten in eight, so a lookup past
# the eighth is an exploration that is not converging, and no run needs more
# than fourteen rounds to write what it decided.
WRAP_UP_ROUND = 8
STOP_ROUND = 14

WRAP_UP_NOTICE = (
    "[SYSTEM NOTICE] This run is nearly out of time and no longer offers lookups. "
    "Record what you have already decided, in one response, then answer in one "
    "line. Do not start anything new."
)
STOP_NOTICE = (
    "[SYSTEM NOTICE] This run is out of time and offers no tool. Answer in one "
    "line, now."
)


class HookBudget(AbstractCapability[None]):
    """Take lookups away, then every tool, as the hook's budget runs out."""

    def __init__(self, deadline: HookDeadline) -> None:
        self._deadline = deadline

    async def before_model_request(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        spent = self._deadline.fraction_spent()
        parameters = request_context.model_request_parameters
        # `run_step` counts the request being prepared, from 1.
        if spent >= STOP_AT or ctx.run_step >= STOP_ROUND:
            tools = []
            notice = STOP_NOTICE
        elif spent >= WRAP_UP_AT or ctx.run_step >= WRAP_UP_ROUND:
            tools = [
                tool
                for tool in parameters.function_tools
                if (tool.metadata or {}).get(CAPABILITY_ATTR) is not Capability.READ
            ]
            notice = WRAP_UP_NOTICE
        else:
            return request_context
        return _with_notice(
            replace(
                request_context,
                model_request_parameters=replace(parameters, function_tools=tools),
            ),
            notice,
        )


def _with_notice(
    request_context: ModelRequestContext, notice: str
) -> ModelRequestContext:
    """*request_context* whose last request also carries *notice*, for this call only.

    The messages are the request's own copy, so the run's history keeps what the
    model was really told and a later round is not told twice.
    """
    messages = list(request_context.messages)
    if not messages or not isinstance(messages[-1], ModelRequest):
        return request_context
    last = messages[-1]
    messages[-1] = replace(last, parts=[*last.parts, UserPromptPart(content=notice)])
    return replace(request_context, messages=messages)
