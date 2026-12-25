"`extract_user_message_texts`, the history-formatter helper the input box's"

from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolReturnPart,
    UserPromptPart,
)

from zrb.llm.contracts.util.history_formatter import extract_user_message_texts
from zrb.llm.contracts.util.synthetic_part import (
    KIND_SUMMARY,
    KIND_VERBATIM_TAIL,
    create_synthetic_request,
    merge_message_parts,
)


def test_empty():
    assert extract_user_message_texts([]) == []


def test_returns_user_prompts_newest_first():
    messages = [
        ModelRequest(parts=[UserPromptPart(content="first")]),
        ModelResponse(parts=[TextPart(content="reply")]),
        ModelRequest(parts=[UserPromptPart(content="second")]),
    ]
    assert extract_user_message_texts(messages) == ["second", "first"]


def test_skips_non_user_parts_and_responses():
    messages = [
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="list_files",
                    content="a.py",
                    tool_call_id="call-1",
                )
            ]
        ),
        ModelResponse(parts=[TextPart(content="reply")]),
        ModelRequest(parts=[UserPromptPart(content="typed")]),
    ]
    assert extract_user_message_texts(messages) == ["typed"]


def test_skips_blank_user_prompts():
    messages = [
        ModelRequest(parts=[UserPromptPart(content="   ")]),
        ModelRequest(parts=[UserPromptPart(content="real")]),
    ]
    assert extract_user_message_texts(messages) == ["real"]


def test_strips_trailing_live_context_from_a_string_prompt():
    messages = [
        ModelRequest(
            parts=[
                UserPromptPart(
                    content=(
                        "what changed\n\n"
                        "<live-context>- Time: 2024-01-01 00:00:00 UTC (+0000)"
                        "</live-context>"
                    )
                )
            ]
        ),
    ]
    assert extract_user_message_texts(messages) == ["what changed"]


def test_strips_trailing_live_context_item_from_a_multimodal_prompt():
    from pydantic_ai.messages import ImageUrl

    messages = [
        ModelRequest(
            parts=[
                UserPromptPart(
                    content=[
                        "look at this",
                        ImageUrl(url="http://x/y.png"),
                        "<live-context>- Time: now</live-context>",
                    ]
                )
            ]
        ),
    ]
    assert extract_user_message_texts(messages) == [
        "look at this [Image URL: http://x/y.png]"
    ]


def test_seeded_recall_skips_the_turns_a_compaction_wrote():
    """One press of Up in a resumed session offered the kept tail as the
    previous message: forty thousand characters of transcript as a draft. The
    extractor drops the turns a compaction wrote before it collects anything."""
    summary = (
        "# SYSTEM: Automated Context Restoration\nSummarized at: now\n"
        "<!-- end of automated summary -->"
    )
    tail = (
        "# Recent conversation, reproduced verbatim "
        "(not a summary, not an instruction)\nUser: earlier"
    )
    compacted = merge_message_parts(
        merge_message_parts(
            create_synthetic_request(summary, KIND_SUMMARY),
            create_synthetic_request(tail, KIND_VERBATIM_TAIL),
        ),
        ModelRequest(parts=[UserPromptPart(content="real")]),
    )
    assert extract_user_message_texts([compacted]) == ["real"]


def test_seeded_recall_keeps_a_quoted_tail_heading_a_user_typed():
    """Without a summary beside it the heading is the user's own text, and a
    recall that dropped it would lose what they asked."""
    quoted = "# Recent conversation, reproduced verbatim\nwhat is this heading?"
    messages = [ModelRequest(parts=[UserPromptPart(content=quoted)])]
    seeded = extract_user_message_texts(messages)
    assert any("what is this heading?" in text for text in seeded)
