"""Tasks that generate and validate UUIDs, one version at a time.

Generation uses the standard library's `uuid`. A version-specific validate task
checks the shape and the version, and the generic one accepts any version."""

import uuid

from zrb.builtin.group import (
    uuid_group,
    uuid_v1_group,
    uuid_v3_group,
    uuid_v4_group,
    uuid_v5_group,
)
from zrb.context.any_context import AnyContext
from zrb.input.option_input import OptionInput
from zrb.input.str_input import StrInput
from zrb.task.make_task import make_task

_NAMESPACES = {
    "dns": uuid.NAMESPACE_DNS,
    "url": uuid.NAMESPACE_URL,
    "oid": uuid.NAMESPACE_OID,
    "x500": uuid.NAMESPACE_X500,
}


def _is_valid_uuid(id_value: str, version: int | None = None) -> bool:
    """Whether *id_value* is a well-formed UUID, optionally of *version*.

    The version has to be compared, not handed to the parser:
    `uuid.UUID(value, version=N)` *sets* the version bits of whatever it reads,
    so it accepts a v4 string as a v1 one. Omit *version* to accept any.
    """
    try:
        parsed = uuid.UUID(id_value)
    except (AttributeError, TypeError, ValueError):
        return False
    return version is None or parsed.version == version


@make_task(
    name="generate-uuid-v1",
    description="🔨 Generate UUID V1",
    input=[
        StrInput(
            name="node",
            description="48-bit hardware address as integer (leave empty for random)",
            prompt="Enter node address (48-bit integer)",
            allow_empty=True,
        ),
        StrInput(
            name="clock-seq",
            description="14-bit sequence number as integer (leave empty for random)",
            prompt="Enter clock sequence (14-bit integer)",
            allow_empty=True,
        ),
    ],
    group=uuid_v1_group,
    alias="generate",
)
def generate_uuid_v1(ctx: AnyContext) -> str:
    result = str(
        uuid.uuid1(
            node=int(ctx.input.node) if ctx.input.node != "" else None,
            clock_seq=int(ctx.input.clock_seq) if ctx.input.clock_seq != "" else None,
        )
    )
    ctx.print(result)
    return result


@make_task(
    name="generate-uuid-v3",
    description="🔨 Generate UUID v3 (MD5 namespace-based)",
    input=[
        OptionInput(
            name="namespace",
            description="Namespace for v3",
            prompt="Select a namespace",
            options=list(_NAMESPACES),
        ),
        StrInput(
            name="name",
            description="Name string",
            prompt="Enter the name to namespace-hash",
        ),
    ],
    group=uuid_v3_group,
    alias="generate",
)
def generate_uuid_v3(ctx: AnyContext) -> str:
    namespace = _NAMESPACES[ctx.input.namespace]
    result = str(uuid.uuid3(namespace, ctx.input.name))
    ctx.print(result)
    return result


@make_task(
    name="generate-uuid-v4",
    description="🔨 Generate UUID v4 (random)",
    group=uuid_v4_group,
    alias="generate",
)
def generate_uuid_v4(ctx: AnyContext) -> str:
    result = str(uuid.uuid4())
    ctx.print(result)
    return result


uuid_group.add_task(generate_uuid_v4, alias="generate")


@make_task(
    name="generate-uuid-v5",
    description="🔨 Generate UUID v5 (SHA1 namespace-based)",
    input=[
        OptionInput(
            name="namespace",
            description="Namespace for v5",
            prompt="Select a namespace",
            options=list(_NAMESPACES),
        ),
        StrInput(
            name="name",
            description="Name string",
            prompt="Enter the name to namespace-hash",
        ),
    ],
    group=uuid_v5_group,
    alias="generate",
)
def generate_uuid_v5(ctx: AnyContext) -> str:
    namespace = _NAMESPACES[ctx.input.namespace]
    result = str(uuid.uuid5(namespace, ctx.input.name))
    ctx.print(result)
    return result


@make_task(
    name="validate-uuid",
    description="✅ Validate UUID",
    input=StrInput(name="id"),
    group=uuid_group,
    alias="validate",
)
def validate_uuid(ctx: AnyContext) -> bool:
    return _is_valid_and_reported(ctx, None)


@make_task(
    name="validate-uuid-v1",
    description="✅ Validate UUID V1",
    input=StrInput(name="id"),
    group=uuid_v1_group,
    alias="validate",
)
def validate_uuid_v1(ctx: AnyContext) -> bool:
    return _is_valid_and_reported(ctx, 1)


@make_task(
    name="validate-uuid-v3",
    description="✅ Validate UUID V3",
    input=StrInput(name="id"),
    group=uuid_v3_group,
    alias="validate",
)
def validate_uuid_v3(ctx: AnyContext) -> bool:
    return _is_valid_and_reported(ctx, 3)


@make_task(
    name="validate-uuid-v4",
    description="✅ Validate UUID V4",
    input=StrInput(name="id"),
    group=uuid_v4_group,
    alias="validate",
)
def validate_uuid_v4(ctx: AnyContext) -> bool:
    return _is_valid_and_reported(ctx, 4)


@make_task(
    name="validate-uuid-v5",
    description="✅ Validate UUID V5",
    input=StrInput(name="id"),
    group=uuid_v5_group,
    alias="validate",
)
def validate_uuid_v5(ctx: AnyContext) -> bool:
    return _is_valid_and_reported(ctx, 5)


def _is_valid_and_reported(ctx: AnyContext, version: int | None) -> bool:
    label = "UUID" if version is None else f"UUID V{version}"
    is_valid = _is_valid_uuid(ctx.input.id, version)
    ctx.print(f"Valid {label}" if is_valid else f"Invalid {label}")
    return is_valid
