"""What a hook is handed: the turn, capped, without the writer's thinking.

The scaffold is `test_hook_agent.py`'s — the same patched `pydantic_ai.Agent`
and model resolver — because this is the same callable, read for what reaches
it rather than for what it returns.
"""

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
)
from test_hook_agent import _agent_returning, _patched_agent

from zrb.llm.capabilities.hook.contracts.interface import HookContext
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.util.history_formatter import TranscriptPolicy
from zrb.llm.engine.agent.hook_agent import _event_text, create_agent_hook


@pytest.mark.asyncio
async def test_a_hook_reads_a_capped_transcript_without_the_writers_thinking():
    """The reviewer is handed the turn, with one cap on it (#989).

    A hook fires outside the turn loop, so its opening request reads no cached
    prefix and pays nearly all of its prompt fresh; the measured turns were
    24–58% tool returns and 1–11% tool calls, which is where the cap goes. Both
    ends of a return survive with the gap named — a head-only cut can invert
    what the return said — and a memory tool's return arrives whole, because
    that is what a claim is read out of.
    """
    shell_output = "HEAD-MARK" + "x" * 5_000 + "TAIL-MARK"
    memory_output = "MEMORY-HEAD" + "y" * 5_000 + "MEMORY-TAIL"
    turn = [
        ModelResponse(
            parts=[
                ThinkingPart(content="the writer's own deliberation"),
                ToolCallPart(tool_name="Shell", args={"cmd": "ls"}, tool_call_id="c1"),
                ToolCallPart(
                    tool_name="Remember", args={"note": "x"}, tool_call_id="c2"
                ),
                TextPart(content="done"),
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="Shell", content=shell_output, tool_call_id="c1"
                ),
                ToolReturnPart(
                    tool_name="Remember", content=memory_output, tool_call_id="c2"
                ),
            ]
        ),
    ]
    config = AgentHookConfig(system_prompt="sp", model="fake-model")
    hook = create_agent_hook(config)
    context = HookContext(event=HookEvent.STOP, event_data={"turn": turn})

    agent_cls = _agent_returning("plain")
    mock_config, mock_module = _patched_agent(agent_cls)
    with mock_config as mock_resolve_model, mock_module:
        mock_resolve_model.return_value = "resolved"
        await hook(context)

    user_input = agent_cls.return_value.run.call_args.args[0]
    assert "HEAD-MARK" in user_input
    assert "TAIL-MARK" in user_input
    assert "TRUNCATED" in user_input
    assert memory_output in user_input
    assert "deliberation" not in user_input


@pytest.mark.asyncio
async def test_a_hook_reads_capped_arguments_and_a_config_can_keep_them_whole():
    """The arguments are the turn's other large thing, and now carry a budget.

    #989 counted tool calls at 1–11% of a transcript *by number*, which is why
    they were left whole; by size one `Write` or board write holds the whole
    deliverable, and that is the largest single item a turn hands a reader. Both
    ends survive — the path at the front, the content at the back — and a hook
    whose config names its own policy is rendered through that instead, so a
    reviewer that needs the whole argument can still ask for it.
    """
    write_body = "HEAD-MARK" + "z" * 6_000 + "TAIL-MARK"
    turn = [
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="Write",
                    args={"path": "some/file.txt", "content": write_body},
                    tool_call_id="c1",
                ),
            ]
        ),
    ]
    context = HookContext(event=HookEvent.STOP, event_data={"turn": turn})

    capped = _event_text(context, AgentHookConfig(system_prompt="sp"))
    assert "some/file.txt" in capped
    assert "TRUNCATED" in capped
    assert write_body not in capped
    assert "TAIL-MARK" in capped

    whole = _event_text(
        context, AgentHookConfig(system_prompt="sp", render_policy=TranscriptPolicy())
    )
    assert write_body in whole


def test_a_hook_carries_its_own_cut_and_a_misspelled_field_is_refused():
    """The cap belongs to the hook, so a hook file says it in its own config.

    One number shared by every hook cannot fit both a reviewer reading a whole
    turn and a judge reading one claim, so the policy is read from the config as
    the hook wrote it — and a name that is not a policy field is refused, because
    a hook silently rendered through the default is a hook reading what its
    author did not ask for.
    """
    write_body = "HEAD-MARK" + "z" * 6_000 + "TAIL-MARK"
    turn = [
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="Write",
                    args={"path": "some/file.txt", "content": write_body},
                    tool_call_id="c1",
                ),
            ]
        ),
    ]
    context = HookContext(event=HookEvent.STOP, event_data={"turn": turn})

    whole = _event_text(
        context,
        AgentHookConfig(system_prompt="sp", render_policy={"tool_call_args_chars": 0}),
    )
    assert write_body in whole

    with pytest.raises(ValueError, match="no field tool_call_args_char;"):
        _event_text(
            context,
            AgentHookConfig(
                system_prompt="sp", render_policy={"tool_call_args_char": 500}
            ),
        )
