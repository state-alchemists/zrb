"""Fixtures shared by the finish-nudge gate's tests: a gate whose judge is a
stub, the Stop payload it reads, and the results that blocked the turn."""

import asyncio
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.test import TestModel

from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.skill_frontmatter import reset_skill_hook_configs
from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot


@pytest.fixture(autouse=True)
def _clean_skill_hook_configs():
    "Skill frontmatter hooks are process-wide state: a test that scans a skill"
    reset_skill_hook_configs()
    yield
    reset_skill_hook_configs()


@pytest.fixture
def gate():
    "Switch the gate on and replace the judge; the context yields the"
    return _gate


@pytest.fixture
def stop():
    "Fire a Stop event with the gate's payload fields."
    return _stop


@pytest.fixture
def blocked():
    "The results among a Stop's that block it."
    return _blocked


@contextmanager
def _gate(
    report="done",
    success=True,
    enabled=True,
    builder=True,
    timeout=240,
    delay=0.0,
    max_tracked_turns=64,
    configs=None,
):
    seen: list = []
    cancelled: list = []

    def build(config, name=""):
        if configs is not None:
            configs.append(config)

        async def judge(context):
            seen.append(context)
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                cancelled.append(context)
                raise
            output = report.pop(0) if isinstance(report, list) else report
            return HookResult(success=success, output=output)

        return judge

    with (
        patch("zrb.llm.capabilities.hook.builtin.finish_nudge.CFG") as cfg,
        patch(
            "zrb.llm.capabilities.hook.builtin.finish_nudge.get_agent_hook_builder",
            return_value=build if builder else None,
        ),
    ):
        cfg.LLM_FINISH_NUDGE_ENABLED = enabled
        cfg.LLM_FINISH_NUDGE_TIMEOUT = timeout
        cfg.LLM_FINISH_NUDGE_MAX_TRACKED_TURNS = max_tracked_turns
        cfg.LOGGER = MagicMock()
        yield seen, cancelled


async def _stop(
    manager,
    turn=None,
    output=None,
    changed_paths=(),
    stop_hook_active=False,
    run_scope="run-1",
    nested_run=False,
    turn_id=None,
    queued_message=False,
    last_request="recorded",
    answer_presented=None,
):
    payload = {
        "output": output,
        "turn": [] if turn is None else turn,
        "changed_paths": list(changed_paths),
        "wrote_files": bool(changed_paths),
        "run_scope": run_scope,
        "nested_run": nested_run,
        "turn_id": turn_id,
        "queued_message": queued_message,
        "last_request": (
            turn_snapshot() if last_request == "recorded" else last_request
        ),
    }
    if answer_presented is not None:
        payload["answer_presented"] = answer_presented
    return await manager.execute_hooks(
        HookEvent.STOP,
        payload,
        stop_hook_active=stop_hook_active,
    )


def _blocked(results) -> list:
    return [r for r in results if r.blocked or r.decision == "block"]


def turn_snapshot() -> RequestSnapshot:
    """A turn's last request as the runner records it, for the judge to fork."""
    asked = ModelRequest(parts=[UserPromptPart(content="Fix the parser.")])
    return RequestSnapshot(
        model=TestModel(),
        messages=(asked,),
        response=ModelResponse(parts=[TextPart(content="The parser is fixed.")]),
        model_settings=None,
        parameters=ModelRequestParameters(),
    )
