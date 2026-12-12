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

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.interface import HookContext
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.util.history_formatter import TranscriptPolicy
from zrb.llm.engine.agent.hook_agent import _event_text, create_agent_hook


@pytest.mark.asyncio
async def test_a_hook_reads_a_capped_transcript_without_the_writers_thinking():
    """The reviewer is handed the turn, with one cap on it.

    A hook fires outside the turn loop, so its opening request reads no cached
    prefix and pays nearly all of its prompt fresh; tool returns are the larger
    share by size, which is where the cap goes. Both ends of a return survive
    with the gap named — a head-only cut can invert what the return said — and a
    memory tool's return arrives whole, because that is what a claim is read out
    of.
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


def test_the_return_cut_is_600_at_each_end():
    """One number for one shape: 600 at the top, 600 at the bottom.

    The tail used to be 800 against a 1,200 head, which is two numbers to hold
    for one cut. A hook that needs more than a fragment re-derives the file with
    `Read` — that is why the shipped reviewer carries it — so the cut can be
    small enough to be worth making.
    """
    content = "X" * 600 + "OMITTED" + "Y" * 600
    turn = [
        ModelResponse(
            parts=[
                ToolCallPart(tool_name="Shell", args={"cmd": "ls"}, tool_call_id="c1")
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(tool_name="Shell", content=content, tool_call_id="c1")
            ]
        ),
    ]
    rendered = _event_text(
        HookContext(event=HookEvent.STOP, event_data={"turn": turn}),
        AgentHookConfig(system_prompt="sp"),
    )

    # The content is 600 characters, then a word no cut could produce, then 600
    # more: counting what survived says where each edge fell, and the marker
    # carries the seven characters between them.
    assert rendered.count("X") == 600
    assert rendered.count("Y") == 600
    assert "OMITTED" not in rendered
    assert "TRUNCATED 7 chars" in rendered


@pytest.mark.asyncio
async def test_a_hook_reads_capped_arguments_and_a_config_can_keep_them_whole():
    """The arguments are the turn's other large thing, and carry a budget.

    By number a tool call is a small slice of a transcript, but by size one
    `Write` or board write holds the whole deliverable — the largest single item
    a turn hands a reader. Both ends survive — the path at the front, the
    content at the back — and a hook whose config names its own policy is
    rendered through that instead, so a reviewer that needs the whole argument
    can still ask for it.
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


def _write_turn(body: str, tool_name: str = "Write") -> HookContext:
    """A Stop payload whose whole content is one `Write` of *body*."""
    return HookContext(
        event=HookEvent.STOP,
        event_data={
            "turn": [
                ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name=tool_name,
                            args={"path": "some/file.txt", "content": body},
                            tool_call_id="c1",
                        )
                    ]
                )
            ]
        },
    )


def test_the_shared_cut_is_a_setting(monkeypatch):
    """How much of a call reaches a hook is what the deployment pays for.

    A hook's opening request reads no cached prefix, so nearly every token of
    its prompt is fresh. That makes the two numbers a cost decision for whoever
    runs the deployment, and the file cannot be edited by them.
    """
    body = "HEAD-MARK" + "z" * 6_000 + "TAIL-MARK"
    context = _write_turn(body)
    assert body not in _event_text(context, AgentHookConfig(system_prompt="sp"))

    monkeypatch.setenv(f"{CFG.ENV_PREFIX}_LLM_HOOK_TOOL_CALL_ARGS_CHARS", "0")
    assert body in _event_text(context, AgentHookConfig(system_prompt="sp"))


def test_a_hooks_own_key_beats_the_shared_cut_and_its_own_file(monkeypatch):
    """One hook can move alone, and the deployment speaks last.

    The reviewer is the hook that needs the turn whole, so a deployment raises
    that one key and leaves the shared cut tight for every other hook. A key is
    also a later decision than the `render_policy` the hook was written with,
    and it is the deployment paying the tokens that gets the last word.
    """
    body = "HEAD-MARK" + "z" * 6_000 + "TAIL-MARK"
    context = _write_turn(body)
    prefix = CFG.ENV_PREFIX
    monkeypatch.setenv(f"{prefix}_LLM_HOOK_TOOL_CALL_ARGS_CHARS", "0")
    monkeypatch.setenv(f"{prefix}_LLM_HOOK_MEMORY_REVIEWER_TOOL_CALL_ARGS_CHARS", "100")

    reviewer = AgentHookConfig(system_prompt="sp", name="memory-reviewer")
    assert body not in _event_text(context, reviewer)

    # A hook nothing declares a key for follows the shared cut, even by name.
    other = AgentHookConfig(system_prompt="sp", name="memory-week")
    assert body in _event_text(context, other)

    from_file = AgentHookConfig(
        system_prompt="sp",
        name="memory-reviewer",
        render_policy={"tool_call_args_chars": 0},
    )
    assert body not in _event_text(context, from_file)


def test_a_hook_file_can_keep_another_tools_arguments():
    """A hook that needs a `Write` whole says so by name, as a JSON list.

    The cut it names is the one that moves, and the exemption sits beside it:
    `Write` arrives whole under a 2,000-character cap, and a different call
    under that same cap is cut. The second half is what makes this test able to
    fail — an exemption checked alone passes on a policy that never had a cap,
    which is exactly the shape a policy built from the mapping alone takes.
    """
    body = "HEAD-MARK" + "z" * 6_000 + "TAIL-MARK"
    policy = {"tool_call_args_chars": 500, "tool_call_args_keep": ["Write"]}

    kept = _event_text(
        _write_turn(body), AgentHookConfig(system_prompt="sp", render_policy=policy)
    )
    assert body in kept

    cut = _event_text(
        _write_turn(body, tool_name="WriteOther"),
        AgentHookConfig(system_prompt="sp", render_policy=policy),
    )
    assert body not in cut
    assert "HEAD-MARK" in cut and "TAIL-MARK" in cut


def test_a_hook_file_naming_one_cut_keeps_the_rest_of_the_default():
    """One field in a hook file moves one cut, not every other one.

    A file naming only `tool_call_args_chars` was read as a whole policy, so
    every field it did not name fell back to the dataclass's neutral values: tool
    returns arrived whole, the writer's thinking came back, and the assistant's
    reply was cut because the keep list it never mentioned went with it. Naming
    one number must still hand the hook the transcript the standard policy
    describes.
    """
    reply = "REPLY-HEAD" + "r" * 6_000 + "REPLY-TAIL"
    tool_return = "RETURN-HEAD" + "x" * 5_000 + "RETURN-TAIL"
    context = HookContext(
        event=HookEvent.STOP,
        event_data={
            "turn": [
                ModelResponse(
                    parts=[
                        ThinkingPart(content="the writer's own deliberation"),
                        ToolCallPart(
                            tool_name="Shell", args={"cmd": "ls"}, tool_call_id="c1"
                        ),
                        ToolCallPart(
                            tool_name="final_result",
                            args={"body": reply, "spoken": "said", "emotion": "happy"},
                            tool_call_id="c2",
                        ),
                    ]
                ),
                ModelRequest(
                    parts=[
                        ToolReturnPart(
                            tool_name="Shell", content=tool_return, tool_call_id="c1"
                        )
                    ]
                ),
            ]
        },
    )

    text = _event_text(
        context,
        AgentHookConfig(
            system_prompt="sp", render_policy={"tool_call_args_chars": 2_000}
        ),
    )

    # The reply is the message, and the default keeps it whatever the cap says.
    assert reply in text
    # The return was not named, so it keeps the default's cut at both ends.
    assert tool_return not in text
    assert "RETURN-HEAD" in text and "RETURN-TAIL" in text
    # The writer's thinking stays out, as the default says.
    assert "the writer's own deliberation" not in text


def _reply_turn(body: str) -> HookContext:
    """A Stop payload whose whole content is one reply of *body*."""
    return HookContext(
        event=HookEvent.STOP,
        event_data={
            "turn": [
                ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="final_result",
                            args={
                                "body": body,
                                "spoken": "said out loud",
                                "emotion": "happy",
                            },
                            tool_call_id="c1",
                        )
                    ]
                )
            ]
        },
    )


def test_the_reply_is_handed_over_whole():
    """The reply is the message, not an instruction, so its arguments arrive whole.

    A reader given the front and the back of a reply records the half it read as
    what was said, and what it records is quoted by every later session. The same
    text carried by a `Write` stays capped, because that is a deliverable the turn
    produced rather than the turn's own words.
    """
    said = "HEAD-MARK" + "z" * 6_000 + "TAIL-MARK"

    assert said in _event_text(_reply_turn(said), AgentHookConfig(system_prompt="sp"))
    assert said not in _event_text(
        _write_turn(said), AgentHookConfig(system_prompt="sp")
    )


def test_a_cut_that_is_not_a_number_fails_by_its_own_name(monkeypatch):
    """A typo in a number this expensive is reported, not read as "inherit".

    Falling back silently would render the hook through a cut its deployment
    meant to replace, and nothing would say so.
    """
    monkeypatch.setenv(f"{CFG.ENV_PREFIX}_LLM_HOOK_TOOL_RETURN_HEAD_CHARS", "lots")
    with pytest.raises(ValueError, match="LLM_HOOK_TOOL_RETURN_HEAD_CHARS"):
        _event_text(_write_turn("x"), AgentHookConfig(system_prompt="sp"))
