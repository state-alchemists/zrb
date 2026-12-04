from types import SimpleNamespace

from zrb.llm.presentation.speech.streamed_reply import StreamedReply


def _reply():
    said = []
    return StreamedReply(said.append), said


def _event(kind, **fields):
    return SimpleNamespace(event_kind=kind, **fields)


def _part(part_kind, content=""):
    return SimpleNamespace(part_kind=part_kind, content=content)


def _delta(delta_kind, content):
    return SimpleNamespace(part_delta_kind=delta_kind, content_delta=content)


def _tool_run(**fields):
    """A tool call the run is about to execute: what proves a response was kept."""
    return _event("function_tool_call", **fields)


def test_a_line_before_a_tool_call_is_said_when_the_call_starts():
    """A line written while the model works is meant to be heard before the work
    it introduces. It is held until the response goes on to call a tool, which is
    what proves the run kept it."""
    reply, said = _reply()
    reply.handle_event(_event("part_start", part=_part("text", "Short")))
    reply.handle_event(_event("part_end", part=_part("text")))

    assert said == []
    assert not reply.has_claimed_turn

    reply.handle_event(_tool_run())

    assert said == ["Short"]
    assert reply.has_claimed_turn


def test_a_response_that_calls_no_tool_is_left_to_the_stop_hook():
    """A response that makes no tool call is the turn's answer, or a draft the run
    rejected and will write again. Neither is said from here: the stop hook knows
    how much of the answer the ear gets, and a draft is never said once per
    attempt."""
    reply, said = _reply()
    reply.handle_event(_event("part_delta", delta=_delta("text", "<spoken>One")))
    reply.handle_event(_event("part_end", part=_part("text")))
    reply.flush()
    assert said == []
    assert not reply.has_claimed_turn


def test_a_tool_call_speaks_the_block_that_was_open():
    reply, said = _reply()
    reply.handle_event(_event("part_delta", delta=_delta("text", "<spoken>One")))
    reply.handle_event(_tool_run())
    assert said == ["One"]


def test_a_call_the_run_reports_as_invalid_proves_nothing():
    """A tool call whose arguments failed validation sends the model back for
    better ones without running anything, so it is no proof that the response was
    kept — while a call the run goes on to make is."""
    reply, said = _reply()
    reply.handle_event(
        _event("part_start", part=_part("text", "The parser is fixed. "))
    )
    reply.handle_event(_tool_run(args_valid=False))
    assert said == []
    reply.handle_event(_tool_run())
    assert said == ["The parser is fixed."]


def test_the_output_tool_s_call_is_not_the_proof_a_response_was_kept():
    """The output tool's call is the answer, not work: pydantic-ai reports it as
    `output_tool_call`, and whether it was accepted is known only once the turn
    ends. A response that only answers is the stop hook's."""
    reply, said = _reply()
    reply.handle_event(
        _event("part_start", part=_part("text", "The parser is fixed. "))
    )
    reply.handle_event(_event("part_start", part=_part("tool-call")))
    reply.handle_event(_event("output_tool_call"))
    reply.flush()
    assert said == []


def test_thinking_and_tool_argument_text_is_never_spoken():
    reply, said = _reply()
    reply.handle_event(_event("part_start", part=_part("thinking", "Hmm. Ok. ")))
    reply.handle_event(_event("part_delta", delta=_delta("thinking", "Well. ")))
    reply.handle_event(_event("part_delta", delta=_delta("tool_call", "{}")))
    reply.handle_event(_event("part_end", part=_part("thinking")))
    reply.handle_event(_event("final_result"))
    reply.flush()
    assert not reply.has_claimed_turn
    assert said == []


def test_a_draft_the_run_rejects_is_not_said_once_per_attempt():
    """A voice turn asks for the three fields, so a response written in prose is
    rejected and asked again. Nothing is said while a response is unproven, and
    one that makes no tool call leaves its words to the stop hook: the listener
    hears the answer once, not the rejected draft per attempt."""
    reply, said = _reply()
    for _ in range(3):
        reply.handle_event(
            _event("part_start", index=0, part=_part("text", "The parser is fixed. "))
        )
        reply.handle_event(_event("part_end", part=_part("text")))
    reply.flush()
    assert said == []


def test_reset_starts_the_next_turn_fresh():
    reply, said = _reply()
    reply.handle_event(_event("part_delta", delta=_delta("text", "<spoken>Hello")))
    reply.handle_event(_tool_run())
    reply.reset()
    assert not reply.has_claimed_turn
    reply.handle_event(_event("part_delta", delta=_delta("text", "<spoken>Again")))
    reply.handle_event(_tool_run())
    assert said == ["Hello", "Again"]


def test_reset_drops_the_rest_unspoken():
    reply, said = _reply()
    reply.handle_event(_event("part_delta", delta=_delta("text", "<spoken>unfinished")))
    reply.reset()
    reply.flush()
    assert said == []


def test_a_muted_response_is_silent_until_the_next_response_starts():
    reply, said = _reply()
    reply.handle_event(_event("part_delta", delta=_delta("text", "<spoken>Half of it")))
    reply.mute_response()
    reply.handle_event(_event("part_delta", delta=_delta("text", " and more.")))
    reply.handle_event(_tool_run())
    reply.flush()
    assert said == []
    assert reply.has_claimed_turn

    reply.handle_event(_event("part_start", index=0, part=_part("text", "<spoken>New")))
    reply.handle_event(_tool_run())
    assert said == ["New"]


def test_a_hush_before_the_response_starts_does_not_silence_it():
    """The user submitting a message hushes speech (`interrupt_speech`), which
    lands between turns: there is no response being written to talk over, so the
    reply that comes next is said as usual."""
    reply, said = _reply()
    reply.mute_response()
    reply.handle_event(
        _event("part_start", index=0, part=_part("text", "prose only. "))
    )
    reply.handle_event(_tool_run())
    assert said == ["prose only."]
    assert reply.has_claimed_turn


def test_a_new_response_says_its_prose_as_well_as_its_block():
    """`SpokenSplitter.reset` puts `_speaks_outside` back on; a second response
    in one turn is a new message and says its own prose."""
    reply, said = _reply()
    reply.handle_event(_event("part_delta", delta=_delta("text", "<spoken>One")))
    reply.handle_event(_tool_run())
    reply.handle_event(
        _event("part_start", index=0, part=_part("text", "Checking the log now. "))
    )
    reply.handle_event(_event("part_delta", delta=_delta("text", "<spoken>Two")))
    reply.handle_event(_tool_run())
    assert said == ["One", "Checking the log now.", "Two"]


def test_words_said_before_a_tool_call_do_not_silence_the_answer_after_it():
    """A turn's responses are separate messages, and the claim is about one of
    them. What was said before the tool call has been heard; it says nothing
    about the answer written after it, which is the turn's last word."""
    reply, said = _reply()
    reply.handle_event(
        _event(
            "part_start", index=0, part=_part("text", "<spoken>Let me look.</spoken>")
        )
    )
    reply.handle_event(_tool_run())
    reply.handle_event(
        _event("part_start", index=0, part=_part("text", "It was one bug. "))
    )
    reply.handle_event(_event("part_end", part=_part("text")))
    reply.flush()

    assert said == ["Let me look."]
    # The answer itself is not the stream's: Stop reads it.
    assert not reply.has_claimed_turn
