"""A readiness restart must still release a downstream task.

The restart clears the task's ready flag while its action runs. A sibling
upstream that completes in that window reaches the downstream, finds the
restarted task unready, and leaves; the restart itself has to revisit it.
"""

import asyncio

import pytest

from zrb.task.base.base_task import BaseTask


class TestMonitorTaskReadinessRestartOutlivesSibling:
    """A restart that lasts past a sibling's visit must still release it."""

    @pytest.mark.asyncio
    async def test_downstream_runs_when_the_restarted_action_outlives_the_sibling(
        self,
    ):
        action_calls = 0
        check_calls = 0
        downstream_runs: list[str] = []

        async def action(_ctx):
            nonlocal action_calls
            action_calls += 1
            if action_calls == 1:
                await asyncio.Event().wait()
            # Keep the task unready while the sibling upstream finishes and
            # its traversal is refused.
            await asyncio.sleep(0.2)
            return "restarted"

        async def flaky_check(_ctx):
            nonlocal check_calls
            check_calls += 1
            # Fail every attempt of the first monitor round; pass afterwards.
            if 2 <= check_calls <= 4:
                raise RuntimeError("service went away")

        async def slow_action(_ctx):
            await asyncio.sleep(0.05)
            return "slow"

        async def downstream_action(_ctx):
            downstream_runs.append("downstream")
            return "downstream"

        restarted = BaseTask(
            name="restarted",
            action=action,
            readiness_check=BaseTask(name="flaky-check", action=flaky_check),
            readiness_check_delay=0,
            readiness_check_period=0.01,
            readiness_failure_threshold=1,
            monitor_readiness=True,
        )
        slow_upstream = BaseTask(name="slow-upstream", action=slow_action)
        downstream = BaseTask(name="downstream", action=downstream_action)
        downstream << [restarted, slow_upstream]

        result = await asyncio.wait_for(downstream.async_run(), timeout=10)

        assert action_calls == 2
        assert downstream_runs == ["downstream"]
        assert result == "downstream"
