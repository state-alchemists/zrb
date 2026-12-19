"""The read boundary a hook's tools run under.

A hook calls its tools with `auto_approve`, so no user answers for the files it
opens. What it is handed instead is a policy: a list of roots switches the
sandbox on for that run alone, and no list leaves the turn's own policy in force.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from zrb.llm.capabilities.hook.execution.creator import run_llm_hook
from zrb.llm.capabilities.hook.execution.llm_runner import (
    create_hook_sandbox_policy as _hook_sandbox_policy,
)
from zrb.llm.capabilities.permission.capability import Capability, tag
from zrb.llm.capabilities.sandbox.state import (
    get_current_sandbox_policy,
    get_effective_sandbox_policy,
)

_CREATOR = "zrb.llm.capabilities.hook.execution.creator"


def _agent_seeing(seen: list) -> MagicMock:
    """An agent stub whose `run` records the policy in force while it runs."""
    agent = MagicMock()

    async def run(_prompt):
        seen.append(get_current_sandbox_policy())
        return MagicMock(output="ok")

    agent.run = run
    return MagicMock(return_value=agent)


async def _run_hook(read_paths: tuple[str, ...], seen: list, tools: list | None = None):
    with (
        patch(f"{_CREATOR}.resolve_configured_model", return_value="stub-model"),
        patch(f"{_CREATOR}.create_agent", _agent_seeing(seen)),
        patch(f"{_CREATOR}.record_agent_usage"),
        patch(f"{_CREATOR}.record_standalone_requests"),
    ):
        return await run_llm_hook(
            kind="agent",
            model="stub-model",
            system_prompt="system",
            user_prompt="user",
            tools=tools or [],
            auto_approve=True,
            read_paths=read_paths,
        )


def test_no_read_list_leaves_the_ambient_policy_alone():
    assert _hook_sandbox_policy(()) is None


def test_a_read_list_switches_the_sandbox_on(tmp_path):
    policy = _hook_sandbox_policy((str(tmp_path),))
    assert policy is not None
    assert policy.enabled is True
    assert policy.read_paths == (str(tmp_path),)


def test_a_read_list_keeps_the_deny_roots_under_it(tmp_path):
    """The list narrows a read; it does not lift the floor beneath it."""
    ambient = get_effective_sandbox_policy()
    policy = _hook_sandbox_policy((str(tmp_path),))
    assert policy.deny_read_paths == ambient.deny_read_paths
    assert policy.fallback == ambient.fallback


@pytest.mark.asyncio
async def test_a_hook_runs_under_its_own_read_list(tmp_path):
    seen: list = []
    result = await _run_hook((str(tmp_path),), seen)
    assert result.success is True
    assert len(seen) == 1
    assert seen[0] is not None
    assert seen[0].enabled is True
    assert seen[0].read_paths == (str(tmp_path),)
    # Scoped to the run: the turn that fired the hook keeps the policy it had.
    assert get_current_sandbox_policy() is None


@pytest.mark.asyncio
async def test_a_hook_without_a_read_list_binds_nothing(tmp_path):
    seen: list = []
    await _run_hook((), seen)
    assert seen == [None]


@pytest.mark.asyncio
async def test_a_read_list_refuses_a_shell_tool(tmp_path):
    """A command reads whatever the OS lets it read; the list does not reach it.

    The reviewer's finding: an allow-list that leaves `Shell` in the tool list
    advertises a boundary the shell walks around.
    """
    seen: list = []
    shell = tag(lambda: "ls", Capability.EXECUTE)
    result = await _run_hook((str(tmp_path),), seen, tools=[shell])
    assert result.success is False
    assert "read boundary" in result.output
    assert seen == []


@pytest.mark.asyncio
async def test_a_shell_tool_without_a_read_list_still_runs(tmp_path):
    seen: list = []
    shell = tag(lambda: "ls", Capability.EXECUTE)
    result = await _run_hook((), seen, tools=[shell])
    assert result.success is True
    assert seen == [None]


@pytest.mark.asyncio
async def test_a_read_list_refuses_an_untagged_tool(tmp_path):
    """A tool declaring no capability is refused beside the shell.

    The list is judged on the path arguments the sandbox recognises, and a
    plugin or an MCP server spells its own, so an untagged tool may open what the
    list does not cover. The refusal names it, so the author knows which one to
    tag or drop.
    """

    def read_the_file() -> str:
        return "contents"

    seen: list = []
    result = await _run_hook((str(tmp_path),), seen, tools=[read_the_file])
    assert result.success is False
    assert "read_the_file" in result.output
    assert "read boundary" in result.output
    assert seen == []


@pytest.mark.asyncio
async def test_an_untagged_tool_without_a_read_list_still_runs(tmp_path):
    """No list, no boundary to escape: the deployment's own policy decides."""

    def read_the_file() -> str:
        return "contents"

    seen: list = []
    result = await _run_hook((), seen, tools=[read_the_file])
    assert result.success is True
    assert seen == [None]
