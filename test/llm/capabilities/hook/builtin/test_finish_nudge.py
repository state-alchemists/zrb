"""What the finish-nudge gate decides, when it spends the judge, and what it
costs to decide it.

One path: a judge reads the turn. It reads no phrases, so the language the turn
was written in does not change what it can catch. A turn that only read and
answered never reaches it.
"""

import time

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from zrb.llm.capabilities.hook.manager import HookManager


def _asked(text="Fix the parser and run its tests.") -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=text)])


def _said(text: str) -> ModelResponse:
    return ModelResponse(parts=[TextPart(content=text)])


def _wrote(path="a.py") -> list:
    return [
        ModelResponse(
            parts=[
                ToolCallPart(tool_name="Write", args={"path": path}, tool_call_id="1")
            ]
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="Write", content="ok", tool_call_id="1")]
        ),
    ]


def _looked(path="a.py") -> list:
    return [
        ModelResponse(
            parts=[
                ToolCallPart(tool_name="Read", args={"path": path}, tool_call_id="r1"),
                ToolCallPart(
                    tool_name="Grep", args={"pattern": "def "}, tool_call_id="g1"
                ),
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(tool_name="Read", content="...", tool_call_id="r1"),
                ToolReturnPart(tool_name="Grep", content="a.py:1", tool_call_id="g1"),
            ]
        ),
    ]


def _ran(command="pytest -q", failed=False) -> list:
    return [
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="Shell", args={"command": command}, tool_call_id="s1"
                )
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="Shell",
                    content="2 failed" if failed else "12 passed",
                    tool_call_id="s1",
                    outcome="failed" if failed else "success",
                )
            ]
        ),
    ]


def _called(tool_name: str) -> list:
    return [
        ModelResponse(
            parts=[ToolCallPart(tool_name=tool_name, args={}, tool_call_id="c1")]
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name=tool_name, content="ok", tool_call_id="c1")]
        ),
    ]


@pytest.mark.asyncio
async def test_a_finished_turn_is_left_alone_and_the_judge_reads_the_job(
    gate, stop, blocked
):
    """The judge is handed the job, the answer and what the turn did."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [_asked(), *_wrote(), _said("The parser is fixed.")]
        results = await stop(manager, turn=turn, changed_paths=("a.py",), turn_id="t1")

    assert seen, "the judge ran"
    request = seen[0].event_data
    assert "Fix the parser and run its tests." in request
    assert "The parser is fixed." in request
    assert "Write(path=a.py)" in request
    assert "Files written through the file tools: a.py" in request
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_an_unfinished_turn_is_nudged_once_and_only_once(gate, stop, blocked):
    """One block per turn: a judge that must insist twice has already lost."""
    with gate(report="unfinished — the parser tests were never run."):
        manager = HookManager(search_dirs=[])
        turn = [_asked(), *_ran("true"), _said("The parser is fixed.")]
        first = await stop(manager, turn=turn, turn_id="t1")
        second = await stop(manager, turn=turn, turn_id="t1", stop_hook_active=True)

    assert len(blocked(first)) == 1
    reason = blocked(first)[0].reason
    assert "the parser tests were never run" in reason
    # It arrives as the next *user* prompt, so the text says whose voice it is.
    assert reason.startswith("[SYSTEM FINISH-NUDGE]")
    assert blocked(second) == []


@pytest.mark.asyncio
async def test_a_not_mine_verdict_is_left_alone(gate, stop, blocked):
    """`not-mine` covers the question answered and the question asked."""
    with gate(report="not-mine"):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked(), *_ran("true"), _said("Which one do you want?")],
            turn_id="t1",
        )

    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_verdict_it_cannot_read_never_blocks(gate, stop, blocked):
    """A judge that cannot say the word has not judged."""
    with gate(report="It looks broadly fine to me."):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager, turn=[_asked(), *_ran(), _said("Done.")], turn_id="t1"
        )

    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_failed_judge_never_blocks(gate, stop, blocked):
    with gate(report="", success=False):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager, turn=[_asked(), *_ran(), _said("Done.")], turn_id="t1"
        )

    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_promise_in_another_language_is_judged_like_any_other(
    gate, stop, blocked
):
    """The gate reads no phrases, so the language of the turn changes nothing.

    A closing line that announces work is the same failure in Indonesian, and a
    reader answering the question in the turn's own language catches it where a
    list of English verbs could not.
    """
    said = "Saya akan memperbaiki dua regresi keamanan sekarang."
    with gate(report="unfinished — the two security regressions were not touched.") as (
        seen,
        _,
    ):
        manager = HookManager(search_dirs=[])
        turn = [_asked("Perbaiki semua temuan."), *_ran(), _said(said)]
        results = await stop(manager, turn=turn, output=said, turn_id="t1")

    assert seen, "the judge read the turn"
    assert len(blocked(results)) == 1
    assert "security regressions" in blocked(results)[0].reason


@pytest.mark.asyncio
async def test_waiting_on_the_user_is_the_judges_call_too(gate, stop, blocked):
    """Waiting on a person is a finished turn, and the judge is what says so."""
    with gate(report="not-mine") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [
            _asked("Should I go on?"),
            *_ran("true"),
            _said("Let me know if you want me to go on."),
        ]
        results = await stop(manager, turn=turn, turn_id="t1")

    assert seen, "the judge ran"
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_delegated_sub_agents_run_is_skipped(gate, stop, blocked):
    with gate(report="unfinished — nothing was run.") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked(), *_ran(), _said("The tests pass.")],
            nested_run=True,
            turn_id="t1",
        )

    assert seen == []
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_slow_judge_is_cancelled_and_the_turn_ends(gate, stop, blocked):
    """A judge out of time is not a verdict; the turn ends unjudged."""
    with gate(report="unfinished — late.", delay=5, timeout=1) as (seen, cancelled):
        manager = HookManager(search_dirs=[])
        started = time.monotonic()
        results = await stop(
            manager, turn=[_asked(), *_ran(), _said("Done.")], turn_id="t1"
        )
        elapsed = time.monotonic() - started

    assert elapsed < 4
    assert seen
    assert cancelled
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_the_gate_is_registered_by_the_manager_only_while_it_is_on(
    gate, stop, blocked
):
    """On by default is a default, not a fact: one setting turns it off.

    Registration is what this test sees: the same turn is nudged with the gate
    on and left alone with it off, the judge's verdict unchanged.
    """
    turn = [_asked(), *_ran("true"), _said("The parser is fixed.")]
    report = "unfinished — the parser tests were never run."

    with gate(enabled=False, report=report):
        manager = HookManager(search_dirs=[])
        off = await stop(manager, turn=turn, turn_id="t1")

    with gate(enabled=True, report=report):
        manager = HookManager(search_dirs=[])
        on = await stop(manager, turn=turn, turn_id="t1")

    assert blocked(off) == []
    assert len(blocked(on)) == 1


@pytest.mark.asyncio
async def test_preamble_text_beside_final_result_does_not_mask_the_call(
    gate, stop, blocked
):
    """When a response carries preamble text alongside `final_result`, the judge
    still receives the `final_result(...)` call rather than only the preamble."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [
            _asked("Check the build."),
            ModelResponse(
                parts=[
                    TextPart(content="Wrapping up."),
                    ToolCallPart(
                        tool_name="final_result",
                        args={
                            "spoken": "All green.",
                            "body": "12 passed.",
                            "emotion": "happy",
                        },
                        tool_call_id="f1",
                    ),
                ]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="final_result",
                        content="Final result processed.",
                        tool_call_id="f1",
                    )
                ]
            ),
        ]
        results = await stop(
            manager,
            turn=turn,
            output='final_result({"spoken": "All green.", "body": "12 passed.", "emotion": "happy"})',
            turn_id="t-voice",
        )

    assert seen, "the judge ran"
    request = seen[0].event_data
    assert "Wrapping up." in request
    assert (
        'final_result({"spoken": "All green.", "body": "12 passed.", "emotion": "happy"})'
        in request
    )
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_turn_with_no_tool_call_does_not_spend_the_judge(gate, stop, blocked):
    """A turn that only answered a question has no step it could have missed."""
    with gate(report="unfinished — nothing was done.") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked("What does --force do?"), _said("It overwrites.")],
            turn_id="t1",
        )

    assert seen == [], "the judge was not built"
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_turn_that_only_looked_does_not_spend_the_judge(gate, stop, blocked):
    """Reading and answering cannot leave work undone, so the judge stays home."""
    with gate(report="unfinished — nothing was done.") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked("Where is the parser?"), *_looked(), _said("In a.py.")],
            turn_id="t1",
        )

    assert seen == []
    assert blocked(results) == []


@pytest.mark.parametrize(
    "tool_name",
    [
        "Read",
        "LS",
        "Glob",
        "Grep",
        "AnalyzeFile",
        "WebSearch",
        "WebFetch",
        "SearchMemory",
        "TodoRead",
        "ActivateSkill",
        "SearchSkill",
        "LspFindDefinition",
        "LspFindReferences",
        "LspGetDiagnostics",
        "LspGetDocumentSymbols",
        "LspGetWorkspaceSymbols",
        "LspGetHoverInfo",
        "LspListServers",
        "ListWorktrees",
    ],
)
@pytest.mark.asyncio
async def test_every_pure_lookup_is_skipped(gate, stop, tool_name):
    with gate(report="unfinished — nothing was done.") as (seen, _):
        manager = HookManager(search_dirs=[])
        await stop(
            manager,
            turn=[_asked("Anything?"), *_called(tool_name), _said("Nothing.")],
            turn_id="t1",
        )

    assert seen == []


@pytest.mark.parametrize(
    "tool_name",
    [
        "Write",
        "Edit",
        "RM",
        "MV",
        "Shell",
        "MonitorProcess",
        "TodoWrite",
        "EnterPlanMode",
        "ExitPlanMode",
        "DelegateToAgent",
        "SendMessageToSubagent",
        "LspRenameSymbol",
        "SomeNewTool",
    ],
)
@pytest.mark.asyncio
async def test_every_other_call_is_judged(gate, stop, tool_name):
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        await stop(
            manager,
            turn=[_asked("Anything?"), *_called(tool_name), _said("Nothing.")],
            turn_id="t1",
        )

    assert len(seen) == 1


@pytest.mark.asyncio
async def test_a_shell_turn_is_judged(gate, stop, blocked):
    """The claim the judge exists for: "I ran the tests and they pass"."""
    with gate(report="unfinished — the tests were never run.") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked(), *_ran("pytest -q"), _said("All tests pass.")],
            turn_id="t1",
        )

    assert seen, "the judge ran"
    assert len(blocked(results)) == 1


@pytest.mark.asyncio
async def test_a_write_turn_is_judged(gate, stop, blocked):
    with gate(report="unfinished — the import was not added.") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked(), *_wrote(), _said("The parser is fixed.")],
            changed_paths=("a.py",),
            turn_id="t1",
        )

    assert seen, "the judge ran"
    assert len(blocked(results)) == 1


@pytest.mark.asyncio
async def test_a_turn_with_a_failed_shell_return_is_judged(gate, stop, blocked):
    """A failed command is still a command: the turn may have claimed otherwise."""
    with gate(report="unfinished — the tests failed.") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked(), *_ran("pytest -q", failed=True), _said("All tests pass.")],
            turn_id="t1",
        )

    assert seen, "the judge ran"
    assert len(blocked(results)) == 1
