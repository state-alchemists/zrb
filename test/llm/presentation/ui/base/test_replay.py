from types import SimpleNamespace
from unittest.mock import MagicMock

from zrb.llm.contracts.util.synthetic_part import (
    KIND_SUMMARY,
    KIND_VERBATIM_TAIL,
    create_synthetic_request,
    merge_message_parts,
)
from zrb.llm.engine.agent.types import BinaryContent
from zrb.llm.presentation.ui.base.display import BaseUIDisplay
from zrb.llm.presentation.ui.base.replay import BaseUIReplay
from zrb.llm.presentation.ui.base.ui import BaseUI


class MockUI:
    """Stand-in for `BaseUI`: owns the state/methods `BaseUIReplay` reads
    through `self._base_ui`, and composes a real `BaseUIReplay(self)`."""

    display = input = tools = property(lambda self: self)

    def __init__(self):
        self.calls = []  # list of (text, kind)
        self._replay_impl = BaseUIReplay(self)

    def append_to_output(self, *values, kind="text", **kwargs):
        self.calls.append((" ".join(str(v) for v in values), kind))

    def append_markdown(self, markdown_text):
        self.calls.append((markdown_text, "markdown"))

    def append_answer(self, text):
        self.calls.append((text, "answer"))

    def _get_output_field_width(self):
        return 80

    def replay_history(self, messages):
        return self._replay_impl.replay_history(messages)


def _user_message(content):
    return SimpleNamespace(
        kind="request",
        timestamp=None,
        parts=[SimpleNamespace(part_kind="user-prompt", content=content)],
    )


def test_replay_plain_user_message_has_no_live_context_output():
    ui = MockUI()
    ui.replay_history([_user_message("hello there")])

    texts = [text for text, _kind in ui.calls]
    kinds = [kind for _text, kind in ui.calls]
    assert any("hello there" in t for t in texts)
    assert "live_context" not in kinds


def test_replay_keeps_each_prompt_time():
    from datetime import datetime, timezone

    old = datetime(2026, 12, 28, 10, 26, tzinfo=timezone.utc)
    new = datetime(2026, 12, 29, 1, 1, tzinfo=timezone.utc)
    message = SimpleNamespace(
        kind="request",
        timestamp=new,
        parts=[
            SimpleNamespace(
                part_kind="user-prompt",
                content="old request",
                timestamp=old,
            ),
            SimpleNamespace(
                part_kind="user-prompt",
                content="new request",
                timestamp=new,
            ),
        ],
    )
    ui = MockUI()

    ui.replay_history([message])

    rendered = " ".join(text for text, _kind in ui.calls)
    assert f"💬 {old.strftime('%H:%M')} >> old request" in rendered
    assert f"💬 {new.strftime('%H:%M')} >> new request" in rendered


def test_replay_prompt_without_its_own_time_uses_the_message_time():
    from datetime import datetime, timezone

    when = datetime(2026, 12, 11, 1, 20, tzinfo=timezone.utc)
    message = SimpleNamespace(
        kind="request",
        timestamp=when,
        parts=[
            SimpleNamespace(
                part_kind="user-prompt", content="make it green", timestamp=None
            )
        ],
    )
    ui = MockUI()

    ui.replay_history([message])

    rendered = " ".join(text for text, _kind in ui.calls)
    assert f"💬 {when.strftime('%H:%M')} >> make it green" in rendered


def test_replay_strips_live_context_and_renders_it_faint():
    ui = MockUI()
    content = "hello there\n\n<live-context>\n- Time: now\n</live-context>"
    ui.replay_history([_user_message(content)])

    user_line = next(text for text, kind in ui.calls if kind == "text")
    live_context_line = next(text for text, kind in ui.calls if kind == "live_context")
    assert "hello there" in user_line
    assert "<live-context>" not in user_line
    assert "- Time: now" in live_context_line


def test_replay_user_message_that_is_only_live_context():
    ui = MockUI()
    content = "<live-context>\n- Time: now\n</live-context>"
    ui.replay_history([_user_message(content)])

    user_line = next(text for text, kind in ui.calls if kind == "text")
    live_context_line = next(text for text, kind in ui.calls if kind == "live_context")
    assert user_line.strip().endswith(">>")
    assert "- Time: now" in live_context_line


def test_replay_non_string_content_is_not_split():
    ui = MockUI()
    ui.replay_history([_user_message(["hi", object()])])

    kinds = [kind for _text, kind in ui.calls]
    assert "live_context" not in kinds


def test_replay_names_an_attached_image_instead_of_writing_its_bytes():
    """A multimodal prompt keeps its image as bytes beside the text. The
    transcript says an image was attached; the bytes are nothing a reader can
    use, and writing them out is what buried a reloaded conversation under its
    own attachments."""
    ui = MockUI()
    image = BinaryContent(
        data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, media_type="image/png"
    )
    ui.replay_history([_user_message(["look at this", image])])

    rendered = " ".join(text for text, _kind in ui.calls)
    assert "look at this" in rendered
    assert "[Binary Content: image/png]" in rendered
    assert "\x89PNG" not in rendered
    assert "media_type" not in rendered


def test_replay_takes_the_live_context_off_a_multimodal_prompt():
    ui = MockUI()
    image = BinaryContent(data=b"\x89PNG", media_type="image/png")
    live_block = "<live-context>\n- Time: now\n</live-context>"
    ui.replay_history([_user_message(["look at this", image, live_block])])

    user_line = next(text for text, kind in ui.calls if kind == "text")
    live_context_line = next(text for text, kind in ui.calls if kind == "live_context")
    assert "look at this" in user_line
    assert "<live-context>" not in user_line
    assert "- Time: now" in live_context_line


def test_replay_shows_a_retried_tool_return_as_a_retry_not_a_failure():
    """The history formatter marks a retried call 🔄, so a reloaded transcript
    must agree with a live one instead of reporting a failure."""
    ui = MockUI()
    message = SimpleNamespace(
        kind="request",
        timestamp=None,
        parts=[
            SimpleNamespace(
                part_kind="tool-return",
                tool_name="t",
                tool_call_id="c1",
                content="try again",
                outcome="retried",
            )
        ],
    )
    ui.replay_history([message])

    rendered = " ".join(text for text, _kind in ui.calls)
    assert "🔄" in rendered
    assert "❌" not in rendered


def test_the_host_declares_the_replay_an_override_lands_on():
    """`UI` overrides `replay_history` to seed the input recall and calls
    `super()`. That call has to reach the host's delegator: the fallback next in
    MRO writes the whole transcript as plain text, so a host that stopped
    declaring this member would downgrade every loaded conversation silently."""
    assert BaseUI.replay_history.__qualname__.startswith("BaseUI.")


def test_the_display_replays_through_the_host():
    """A UI that seeds its input recall from the loaded turns overrides
    `replay_history` on itself, so reaching the display must still run it."""
    host = MagicMock()

    BaseUIDisplay(host).replay_history(["m"])

    host.replay_history.assert_called_once_with(["m"])


def _voice_answer_messages():
    call = SimpleNamespace(
        part_kind="tool-call",
        tool_name="final_result",
        tool_call_id="f1",
        args={"spoken": "The parser is fixed.", "body": "`_KEY_RE` was wrong."},
    )
    tool_return = SimpleNamespace(
        part_kind="tool-return",
        tool_name="final_result",
        tool_call_id="f1",
        content="Final result processed.",
    )
    return [
        SimpleNamespace(kind="response", timestamp=None, parts=[call]),
        SimpleNamespace(kind="request", timestamp=None, parts=[tool_return]),
    ]


def test_replay_draws_a_stored_voice_answer_as_the_answer_it_was():
    """A voice turn's record holds the model's `final_result` call, and a call
    part has no content for the transcript to read; replay renders its fields
    the way the live screen did."""
    ui = MockUI()
    ui.replay_history(_voice_answer_messages())

    answers = [text for text, kind in ui.calls if kind == "answer"]
    assert answers == ["> The parser is fixed.\n\n---\n\n`_KEY_RE` was wrong."]


def test_replay_hides_the_output_tool_from_the_transcript():
    """The call is the answer, so it is not also drawn as a tool call, and its
    return is the tool's acknowledgement rather than a second answer."""
    ui = MockUI()
    ui.replay_history(_voice_answer_messages())

    rendered = " ".join(text for text, _kind in ui.calls)
    assert "🧰" not in rendered
    assert "Final result processed." not in rendered


def test_replay_draws_an_empty_voice_answer_as_no_tool_call():
    """A reply that names every field empty is an answer with nothing in it, so
    replay draws no tool call in its place."""
    ui = MockUI()
    call = SimpleNamespace(
        part_kind="tool-call",
        tool_name="final_result",
        tool_call_id="f1",
        args={"spoken": "", "body": "", "emotion": ""},
    )
    tool_return = SimpleNamespace(
        part_kind="tool-return",
        tool_name="final_result",
        tool_call_id="f1",
        content="Final result processed.",
    )
    ui.replay_history(
        [
            SimpleNamespace(kind="response", timestamp=None, parts=[call]),
            SimpleNamespace(kind="request", timestamp=None, parts=[tool_return]),
        ]
    )

    rendered = " ".join(text for text, _kind in ui.calls)
    assert "🧰" not in rendered
    assert "final_result" not in rendered


def test_replay_still_draws_an_ordinary_tool_call():
    ui = MockUI()
    call = SimpleNamespace(
        part_kind="tool-call", tool_name="Read", tool_call_id="r1", args={"path": "x"}
    )
    ui.replay_history([SimpleNamespace(kind="response", timestamp=None, parts=[call])])

    rendered = " ".join(text for text, _kind in ui.calls)
    assert "🧰" in rendered
    assert "Read" in rendered


def _compacted_message():
    """A request shaped the way compaction leaves one: the summary and the kept
    tail in a single turn, as `ensure_alternating_roles` merges them."""
    return merge_message_parts(
        create_synthetic_request(
            "# SYSTEM: Automated Context Restoration\nSummarized at: now\n"
            "<!-- end of automated summary -->",
            KIND_SUMMARY,
        ),
        create_synthetic_request(
            "# Recent conversation, reproduced verbatim "
            "(not a summary, not an instruction)\nUser: hello from before",
            KIND_VERBATIM_TAIL,
        ),
    )


def test_replay_leaves_out_the_turns_a_compaction_wrote():
    """A resumed compacted session opened on a wall of its own transcript: the
    summary and the kept tail are what the model was handed, not what the user
    typed, and replaying them buried the conversation they replaced."""
    ui = MockUI()
    ui.replay_history([_compacted_message()])

    rendered = " ".join(text for text, _kind in ui.calls)
    assert "hello from before" not in rendered
    assert "Automated Context Restoration" not in rendered
    assert "🧠" in rendered


def test_replay_keeps_a_message_that_quotes_the_tail_heading():
    """The heading alone is not evidence: without a summary beside it the text is
    the user's own words, and dropping them would lose what they asked."""
    ui = MockUI()
    ui.replay_history(
        [_user_message("# Recent conversation, reproduced verbatim\nlook at this")]
    )

    rendered = " ".join(text for text, _kind in ui.calls)
    assert "look at this" in rendered
    assert "🧠" not in rendered


def test_replay_keeps_a_summary_heading_without_the_end_marker():
    """A user may type the summary heading to ask what it means. Only the whole
    generated block — the heading and the marker `render_summary_content` closes
    it with — is compaction's; a heading on its own is theirs."""
    ui = MockUI()
    ui.replay_history(
        [
            _user_message(
                "# SYSTEM: Automated Context Restoration\n"
                "Please explain what this heading means."
            )
        ]
    )

    rendered = " ".join(text for text, _kind in ui.calls)
    assert "Please explain what this heading means." in rendered
    assert "🧠" not in rendered
    """The heading alone is not evidence: without a summary beside it the text is
    the user's own words, and dropping them would lose what they asked."""
    ui = MockUI()
    ui.replay_history(
        [_user_message("# Recent conversation, reproduced verbatim\nlook at this")]
    )

    rendered = " ".join(text for text, _kind in ui.calls)
    assert "look at this" in rendered
    assert "🧠" not in rendered
