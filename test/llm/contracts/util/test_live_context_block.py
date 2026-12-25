from zrb.llm.contracts.util.live_context_block import (
    add_hook_context,
    append_live_context,
    split_live_context,
)


def test_split_live_context_returns_none_when_absent():
    message, block = split_live_context("just a plain message")
    assert message == "just a plain message"
    assert block is None


def test_split_live_context_splits_trailing_block():
    content = (
        "what's the weather\n\n<live-context>\n- Time: 2026-01-01\n</live-context>"
    )
    message, block = split_live_context(content)
    assert message == "what's the weather"
    assert block == "<live-context>\n- Time: 2026-01-01\n</live-context>"


def test_split_live_context_handles_block_only_content():
    content = "<live-context>\n- Time: 2026-01-01\n</live-context>"
    message, block = split_live_context(content)
    assert message == ""
    assert block == content


def test_split_live_context_handles_empty_string():
    message, block = split_live_context("")
    assert message == ""
    assert block is None


def test_split_live_context_handles_nested_journal_index():
    content = (
        "hello\n\n<live-context>\n- Time: now\n"
        "<journal-index>\nsome facts\n</journal-index>\n"
        "</live-context>"
    )
    message, block = split_live_context(content)
    assert message == "hello"
    assert block is not None
    assert "<journal-index>" in block
    assert block.endswith("</live-context>")


_HOOK_SECTION = '<hook-context source="UserPromptSubmit">\nctx\n</hook-context>'


def test_add_hook_context_puts_a_section_inside_the_block_end():
    live = "<live-context>\n- Time: now\n</live-context>"
    assert add_hook_context(live, "ctx", "UserPromptSubmit") == (
        f"<live-context>\n- Time: now\n{_HOOK_SECTION}\n</live-context>"
    )


def test_add_hook_context_makes_a_block_when_there_is_none():
    assert add_hook_context("", "ctx", "UserPromptSubmit") == (
        f"<live-context>\n{_HOOK_SECTION}\n</live-context>"
    )


def test_add_hook_context_is_a_no_op_without_context():
    live = "<live-context>\n- Time: now\n</live-context>"
    assert add_hook_context(live, "", "UserPromptSubmit") == live
    assert add_hook_context("", "", "UserPromptSubmit") == ""


def test_a_hook_section_leaves_the_typed_text_alone_after_a_split():
    live = add_hook_context(
        "<live-context>\n- Time: now\n</live-context>", "ctx", "UserPromptSubmit"
    )
    message, block = split_live_context(append_live_context("fix the bug", live))
    assert message == "fix the bug"
    assert block == live


def test_a_hook_section_alone_splits_off_a_multimodal_tail_and_an_empty_prompt():
    live = add_hook_context("", "line one\n\nline two", "UserPromptSubmit")
    assert split_live_context(append_live_context(None, live)) == ("", live)
    assert append_live_context(["image", "text"], live)[-1] == live
    assert split_live_context(append_live_context("typed", live)) == ("typed", live)
