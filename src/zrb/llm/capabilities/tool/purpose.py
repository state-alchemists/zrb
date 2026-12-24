"""The ``purpose`` argument a tool call carries, in one place.

The narrator reads it from a call's arguments before the tool runs and speaks it
in place of the tool's own phrase; no tool body reads it. `requires_purpose` makes
it required in the schema of a tool zrb builds, whether the call acts or only
looks; `add_optional_purpose` gives it to a wrapped tool that never asked for one;
`with_declared_purpose` adds it to a schema zrb does not own; and
`search_tool.SearchToolDeclaration` covers `search_tools`, whose schema pydantic-ai
builds itself.

`PURPOSE_DESCRIPTION` is folded into every declaring tool's schema, so editing it
changes what the model is asked for everywhere at once. Which tools must declare
one is `test_every_tool_outside_the_harness_says_what_the_call_is_for` in
`test/llm/orchestration/test_common_tools.py`.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from functools import update_wrapper
from typing import TYPE_CHECKING, Annotated, Callable, TypeVar, cast

from pydantic import Field

if TYPE_CHECKING:
    from pydantic_ai.tools import ObjectJsonSchema

PURPOSE_DESCRIPTION = (
    "Always fill this: one short phrase saying what this call is FOR — the "
    "intent, not the arguments or the tool's name. It is read aloud to the user."
)

Purpose = Annotated[str, Field(description=PURPOSE_DESCRIPTION)]

_Tool = TypeVar("_Tool", bound=Callable[..., object])

DECLARED_PURPOSE_KEY = "zrb_declared_purpose"
"""Where a `ToolDefinition` extended by zrb records that its `purpose` is zrb's.

The forwarding step drops the argument again on any schema carrying it. A server
that declares `purpose` itself is left alone and its value is forwarded.
"""


def with_declared_purpose(schema: Mapping[str, object]) -> "ObjectJsonSchema | None":
    """*schema* with a required ``purpose``, or ``None`` to leave it alone.

    The JSON-Schema half of `add_optional_purpose`. Required so the schema keeps
    every property required, which a provider's strict mode needs.

    Left alone when it cannot be extended safely: not an object schema (a
    ``$ref`` or a union), properties that are not a mapping, or a ``purpose`` the
    schema already declares.
    """
    if not isinstance(schema, Mapping) or schema.get("type") != "object":
        return None
    properties = schema.get("properties") or {}
    if not isinstance(properties, Mapping) or "purpose" in properties:
        return None
    required = schema.get("required")
    required_list = list(required) if isinstance(required, (list, tuple)) else []
    return {
        **schema,
        "properties": {
            **properties,
            "purpose": {"type": "string", "description": PURPOSE_DESCRIPTION},
        },
        "required": [*required_list, "purpose"],
    }


def requires_purpose(fn: _Tool) -> _Tool:
    """Make ``purpose`` required in the schema a model reads.

    pydantic-ai builds the schema from `inspect.signature`, so moving the
    parameter first without a default is enough; a Python caller may still leave
    it out, since nothing in the body reads it. A function that does not take
    ``purpose``, or takes it already required, is returned unchanged.
    """
    signature = inspect.signature(fn)
    purpose = signature.parameters.get("purpose")
    if purpose is None or purpose.default is inspect.Parameter.empty:
        return fn
    required = purpose.replace(default=inspect.Parameter.empty)
    others = [p for p in signature.parameters.values() if p.name != "purpose"]
    setattr(fn, "__signature__", signature.replace(parameters=[required, *others]))
    return fn


def optional_purpose(fn: _Tool) -> _Tool:
    """A copy of *fn* whose ``purpose`` may be left out of a call.

    For a caller with nobody at the desk: an agent hook narrates to no one, so a
    call that omits the phrase is not worth failing for. The copy carries the
    signature, the name and the attributes, so a capability tag still reads the
    same; the original keeps its required argument, which is what every other
    agent sees.
    """
    signature = inspect.signature(fn)
    purpose = signature.parameters.get("purpose")
    if purpose is None or purpose.default is not inspect.Parameter.empty:
        return fn
    others = [p for p in signature.parameters.values() if p.name != "purpose"]
    at = _find_relaxed_purpose_index(others)
    relaxed = purpose.replace(default="")
    wrapped: Callable[..., object]
    if inspect.iscoroutinefunction(fn):

        async def async_call(*args: object, **kwargs: object) -> object:
            return await fn(*args, **kwargs)

        wrapped = async_call
    else:

        def sync_call(*args: object, **kwargs: object) -> object:
            return fn(*args, **kwargs)

        wrapped = sync_call
    update_wrapper(wrapped, fn)
    setattr(
        wrapped,
        "__signature__",
        signature.replace(parameters=[*others[:at], relaxed, *others[at:]]),
    )
    return cast(_Tool, wrapped)


def _find_relaxed_purpose_index(others: list[inspect.Parameter]) -> int:
    """Where an optional ``purpose`` may sit among *others* without breaking the signature.

    A parameter with a default may not precede one without it, and nothing may
    follow `**kwargs`. The phrase is narration, so its position in the call
    does not matter, only that a call may leave it out.
    """
    for index, parameter in enumerate(others):
        if (
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            or parameter.default is not inspect.Parameter.empty
        ):
            return index
    return len(others)


def has_purpose(fn: Callable[..., object]) -> bool:
    """Whether a function already has a ``purpose`` parameter of its own."""
    try:
        return "purpose" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        # A builtin or C callable: neither readable nor extendable.
        return True


def add_optional_purpose(signature: inspect.Signature) -> inspect.Signature:
    """The same signature with an optional ``purpose`` added.

    For a tool that never asked for one: a user's own, a plugin's. The model obeys
    "Always fill this" on every call, so a schema with nowhere to put the line
    answers `extra_forbidden` and the round is spent again.

    Added last, or before a ``**kwargs`` when the signature has one, so the
    signature stays valid.
    """
    parameter = inspect.Parameter(
        "purpose",
        inspect.Parameter.KEYWORD_ONLY,
        default="",
        annotation=Purpose,
    )
    existing = list(signature.parameters.values())
    at = next(
        (
            index
            for index, current in enumerate(existing)
            if current.kind is inspect.Parameter.VAR_KEYWORD
        ),
        len(existing),
    )
    return signature.replace(parameters=[*existing[:at], parameter, *existing[at:]])
