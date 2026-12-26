"""Tests for chat_session_history.py: a transcript reads like the CLI's replay."""

from unittest.mock import MagicMock

from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from zrb.runner.chat.chat_session_history import list_messages


def _list(messages: list) -> list[tuple[str, str]]:
    history_manager = MagicMock()
    history_manager.load.return_value = messages
    return [
        (row["role"], row["content"])
        for row in list_messages(history_manager, "session")
    ]


def test_a_tool_return_is_a_tool_row_not_a_user_bubble():
    """The request after a tool call carries its return; it is not user text."""
    rows = _list(
        [
            ModelRequest(parts=[UserPromptPart(content="merge it")]),
            ModelResponse(
                parts=[
                    TextPart(content="Merging."),
                    ToolCallPart(
                        tool_name="Shell",
                        args={"command": "gh pr merge 1396"},
                        tool_call_id="c1",
                    ),
                ]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="Shell",
                        content="Command: gh pr merge 1396\nDirectory: /repo",
                        tool_call_id="c1",
                    )
                ]
            ),
            ModelResponse(parts=[TextPart(content="Merged.")]),
        ]
    )

    assert [role for role, _ in rows] == [
        "user",
        "assistant",
        "tool_call",
        "tool_call",
        "assistant",
    ]
    assert rows[0] == ("user", "merge it")
    assert rows[2][1].startswith("🧰 c1 | Shell ")
    assert "gh pr merge 1396" in rows[2][1]
    assert rows[3][1].startswith("🔠 c1 | Shell ")
    assert "Directory: /repo" in rows[3][1]
    assert not any(role == "user" and "Command:" in text for role, text in rows)


def test_a_tool_return_shows_at_most_three_lines():
    rows = _list(
        [
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="Read",
                        content="one\ntwo\nthree\nfour\nfive",
                        tool_call_id="r1",
                    )
                ]
            )
        ]
    )

    header, *body = rows[0][1].split("\n")
    assert header.startswith("🔠 r1 | Read ")
    assert body == ["    one", "    two", "    three"]


def test_thinking_is_its_own_row_and_system_prompts_are_hidden():
    rows = _list(
        [
            ModelRequest(
                parts=[
                    SystemPromptPart(content="You are an agent."),
                    UserPromptPart(content="hi"),
                ]
            ),
            ModelResponse(
                parts=[ThinkingPart(content="The user greets."), TextPart("Hello.")]
            ),
        ]
    )

    assert rows == [
        ("user", "hi"),
        ("thinking", "The user greets."),
        ("assistant", "Hello."),
    ]


def test_a_response_with_only_tool_calls_leaves_no_blank_assistant_row():
    rows = _list(
        [
            ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="Read", args={"path": "a"}, tool_call_id="1"
                    ),
                    ToolCallPart(
                        tool_name="Read", args={"path": "b"}, tool_call_id="2"
                    ),
                ]
            )
        ]
    )

    assert [role for role, _ in rows] == ["tool_call", "tool_call"]


def test_a_tool_row_carries_its_full_form_for_expanding():
    """Expanding a row shows what Ctrl+O shows: every line of the return."""
    history_manager = MagicMock()
    history_manager.load.return_value = [
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="Read",
                    content="one\ntwo\nthree\nfour\nfive",
                    tool_call_id="r1",
                )
            ]
        ),
        ModelRequest(parts=[UserPromptPart(content="thanks")]),
    ]

    tool_row, user_row = list_messages(history_manager, "session")

    assert tool_row["detail"].split("\n")[1:] == [
        "    one",
        "    two",
        "    three",
        "    four",
        "    five",
    ]
    assert user_row["detail"] is None
