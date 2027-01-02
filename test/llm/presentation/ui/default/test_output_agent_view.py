"""Verify output switching while viewing a sub-agent."""

from zrb.util.cli.style import stylize_muted


def _enter_agent_view(ui, sub_agent_text):
    """Park the main transcript behind a sub-agent's view, as
    `UIAgentPicker.enter_agent_view` does."""
    ui.saved_main_output = ui.output_text
    ui.output_follow.park_main(ui.output_field)
    ui.viewing_agent_id = "sub-1"
    ui.set_output_text(sub_agent_text)


def test_main_agent_spans_edit_the_parked_transcript_while_viewing_a_sub_agent(
    editing_ui,
):
    """While a sub-agent's view is on screen the pane holds that sub-agent's
    text; the main agent's live block and keyed lines live in the parked
    transcript, so their edits must land there, never in the pane."""
    ui = editing_ui
    ui.append_to_output("hello")
    ui.mark_thinking_block_start()
    ui.append_to_output("pondering", end="", kind="thinking")
    _enter_agent_view(ui, "[sub-agent] reading files\n")

    ui.update_shell_output("sh", "$ ls")
    ui.append_to_output(" further", end="", kind="thinking")
    ui.update_shell_output("sh", "$ ls\nfile_a")
    thought = ui.collapse_thinking_block("[Thought]", "pondering further")
    shell = ui.finish_shell_output("sh", "[shell]", "$ ls\nfile_a")

    assert thought is True and shell is True
    assert ui.output_text == "[sub-agent] reading files\n"
    parked = ui.saved_main_output
    assert parked == "hello\n" + stylize_muted("[Thought]") + stylize_muted("[shell]")
    assert [parked[block[0] : block[1]] for block in ui.rendered_blocks] == [
        stylize_muted("[Thought]"),
        stylize_muted("[shell]"),
    ]


def test_parked_append_keeps_its_kind_styling(editing_ui, monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")
    ui = editing_ui
    _enter_agent_view(ui, "sub\n")

    ui.append_to_output("Read file.txt", kind="tool_call")

    assert ui.saved_main_output == stylize_muted("Read file.txt\n")


def test_reset_while_viewing_a_sub_agent_empties_the_pane_on_screen(editing_ui):
    """`/clear` with a sub-agent in view: the pane that empties is the visible one,
    so the new-session notice that follows is readable rather than parked."""
    ui = editing_ui
    ui.append_to_output("main transcript")
    _enter_agent_view(ui, "[sub-agent] reading files\n")

    ui.reset_transcript()

    assert ui.viewing_agent_id is None
    assert ui.saved_main_output is None
    assert ui.output_text == ""
    ui.append_to_output("notice")
    assert ui.output_text.strip() == "notice"


def test_main_output_that_lands_while_a_sub_agent_is_viewed_is_unseen_on_return(
    editing_ui,
):
    ui = editing_ui
    ui.append_to_output("one\ntwo\nthree")
    ui.output_field.buffer.cursor_position = 0  # reading the top of the main pane
    _enter_agent_view(ui, "[sub-agent] reading files\n")  # its pane is at its tail
    ui.append_to_output("four")
    # The pane on screen is the sub-agent's: nothing is unseen there yet.
    assert ui.output_follow.unseen is False

    ui.exit_agent_view()

    assert ui.output_follow.unseen is True
    assert ui.output_follow.following is False
    assert ui.output_field.buffer.cursor_position == 0  # where they were reading


def test_nothing_is_unseen_on_return_when_the_main_transcript_did_not_grow(
    editing_ui,
):
    ui = editing_ui
    ui.append_to_output("one\ntwo\nthree")
    ui.output_field.buffer.cursor_position = 0
    _enter_agent_view(ui, "[sub-agent] reading files\n")

    ui.exit_agent_view()

    assert ui.output_follow.unseen is False


def test_main_output_is_seen_on_return_when_the_reader_lands_on_the_tail(editing_ui):
    ui = editing_ui
    ui.append_to_output("one")
    _enter_agent_view(ui, "[sub-agent] reading files\n")
    ui.append_to_output("two")

    ui.exit_agent_view()  # the pane's cursor was at its end, so it is at the tail

    assert ui.output_follow.unseen is False
    assert ui.output_follow.following is True


def test_output_unseen_before_the_sub_agent_view_is_still_unseen_after_it(editing_ui):
    ui = editing_ui
    ui.append_to_output("one\ntwo\nthree")
    ui.output_field.buffer.cursor_position = 0
    ui.append_to_output("four")  # lands behind the reader: unseen
    assert ui.output_follow.unseen is True
    _enter_agent_view(ui, "[sub-agent] reading files\n")

    ui.exit_agent_view()

    assert ui.output_follow.unseen is True
    assert ui.output_field.buffer.cursor_position == 0
