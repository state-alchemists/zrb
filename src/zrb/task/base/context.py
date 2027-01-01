"""Context construction and env/input aggregation for `BaseTask`.

Composed into `BaseTask` as `self._base_context`.
"""

import os
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, TypeVar, cast

from zrb.context.any_context import AnyContext
from zrb.context.any_shared_context import AnySharedContext
from zrb.env.any_env import AnyEnv
from zrb.input.any_input import AnyInput
from zrb.session.any_session import AnySession
from zrb.task.any_task import AnyTask
from zrb.util.string.conversion import to_snake_case

if TYPE_CHECKING:
    from zrb.task.base.base_task import BaseTask

_Item = TypeVar("_Item")


class BaseTaskContext:
    """Builds task execution contexts and aggregates envs/inputs for `BaseTask`."""

    def __init__(self, task: "BaseTask") -> None:
        self._task = task

    def create_context(self, session: AnySession) -> AnyContext:
        """Get the task's context from the session and apply its envs."""
        ctx = session.get_ctx(self._task)
        for env in self._task.envs:
            env.update_context(ctx)
        return ctx

    def fill_shared_context_inputs(
        self,
        shared_ctx: AnySharedContext,
        str_kwargs: dict[str, str] | None = None,
        kwargs: dict[str, Any] | None = None,
    ):
        """Populate the shared context with input values not already set."""
        str_kwarg_dict = str_kwargs if str_kwargs is not None else {}
        kwarg_dict = kwargs if kwargs is not None else {}
        for task_input in self._task.inputs:
            if task_input.name not in shared_ctx.input:
                val = kwarg_dict.get(task_input.name, None)
                if val is None:
                    val = kwarg_dict.get(to_snake_case(task_input.name), None)
                task_input.update_shared_context(
                    shared_ctx,
                    value=val,
                    str_value=str_kwarg_dict.get(task_input.name, None),
                )

    def fill_shared_context_envs(self, shared_ctx: AnySharedContext):
        """Copy OS environment variables missing from the shared context."""
        os_env_map = {
            key: val for key, val in os.environ.items() if key not in shared_ctx.env
        }
        shared_ctx.env.update(os_env_map)

    def get_combined_envs(
        self,
        task_envs: Sequence[AnyEnv | None] | AnyEnv | None = None,
    ) -> list[AnyEnv]:
        """Aggregate envs from the task and its upstreams; later entries win.

        Raises:
            ValueError: if the task appears in its own upstream chain.
        """
        envs: list[AnyEnv] = []
        for upstream in _upstream_closure(self._task):
            if upstream is self._task:
                continue
            _combine_envs(envs, upstream.own_envs)

        if task_envs is not None:
            _combine_envs(envs, task_envs)

        return envs

    def get_combined_inputs(
        self,
        task_inputs: Sequence[AnyInput | None] | AnyInput | None = None,
    ) -> list[AnyInput]:
        """Aggregate inputs from every task a run can reach; first per name wins.

        Upstreams come first, then the task's own inputs, then those of the
        fallbacks, successors and readiness checks the run may execute:
        inputs are filled once per run, so an input only those declare would
        otherwise never get a value. Give such an input a name that says
        whose it is (`deploy-channel`); it is prompted for like the rest
        unless it sets `always_prompt=False` or `allow_empty=True`.

        Raises:
            ValueError: if the task appears in its own upstream chain.
        """
        inputs: list[AnyInput] = []
        upstreams = _upstream_closure(self._task)
        for upstream in upstreams:
            if upstream is self._task:
                continue
            _combine_inputs(inputs, upstream.own_inputs)

        if task_inputs is not None:
            _combine_inputs(inputs, task_inputs)
        for side_task in _side_task_closure(upstreams):
            _combine_inputs(inputs, side_task.own_inputs)
        return inputs


def ensure_env_list(envs: Sequence[AnyEnv | None] | AnyEnv | None) -> list[AnyEnv]:
    """Normalize an env, a sequence of envs or None into a list, dropping None."""
    return _ensure_list(envs, AnyEnv)


def ensure_input_list(
    inputs: Sequence[AnyInput | None] | AnyInput | None,
) -> list[AnyInput]:
    """Normalize an input, a sequence of inputs or None into a list, dropping None."""
    return _ensure_list(inputs, AnyInput)


def _ensure_list(
    items: Sequence[_Item | None] | _Item | None, item_type: type[_Item]
) -> list[_Item]:
    if items is None:
        return []
    if isinstance(items, item_type):
        return [items]
    sequence = cast("Sequence[_Item | None]", items)
    return [item for item in sequence if item is not None]


def _combine_inputs(
    existing_inputs: list[AnyInput],
    new_inputs: Sequence[AnyInput | None] | AnyInput | None,
):
    """Append new inputs to `existing_inputs` in place, skipping duplicate names."""
    input_names = {task_input.name for task_input in existing_inputs}
    for task_input in ensure_input_list(new_inputs):
        if task_input.name not in input_names:
            existing_inputs.append(task_input)
            input_names.add(task_input.name)


def _combine_envs(
    existing_envs: list[AnyEnv],
    new_envs: Sequence[AnyEnv | None] | AnyEnv | None,
):
    """Append new envs to `existing_envs` in place."""
    existing_envs.extend(ensure_env_list(new_envs))


def _upstream_closure(task: "AnyTask") -> list["AnyTask"]:
    """`task` and every transitive upstream, upstream-first, each listed once.

    Iterative to stay linear and avoid recursion limits on long chains.
    Upstream-first order lets a task's own envs override inherited ones.

    Raises:
        ValueError: if `task` is reachable from itself.
    """
    order: list["AnyTask"] = []
    done: set[int] = set()
    # `expanded` marks the post-order visit; `on_path` tells a cycle from a
    # diamond.
    stack: list[tuple["AnyTask", bool]] = [(task, False)]
    on_path: set[int] = set()
    while stack:
        current, expanded = stack.pop()
        key = id(current)
        if expanded:
            on_path.discard(key)
            if key not in done:
                done.add(key)
                order.append(current)
            continue
        if key in done:
            continue
        if key in on_path:
            raise ValueError(
                f"Circular task dependency detected involving '{current.name}'"
            )
        on_path.add(key)
        stack.append((current, True))
        for upstream in reversed(current.upstreams):
            stack.append((upstream, False))
    return order


def _side_task_closure(upstreams: list["AnyTask"]) -> list["AnyTask"]:
    """Every task reachable from *upstreams* through a fallback, successor or
    readiness check (and their own upstreams), excluding *upstreams*."""
    seen = {id(task) for task in upstreams}
    found: list["AnyTask"] = []
    stack = [
        side for task in reversed(upstreams) for side in reversed(_side_tasks(task))
    ]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        found.append(current)
        stack.extend(reversed(current.upstreams + _side_tasks(current)))
    return found


def _side_tasks(task: "AnyTask") -> list["AnyTask"]:
    return task.fallbacks + task.successors + task.readiness_checks
