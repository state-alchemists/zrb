from .test_agent_picker import FakeUI, _session


def test_switching_between_sub_agents_keeps_the_main_transcript_parked():
    ui = FakeUI()
    ui.set_output_text("main transcript")
    first = _session("a", buffer_text="first output")
    second = _session("b", buffer_text="second output")

    ui.enter_agent_view(first)
    ui.enter_agent_view(second)

    assert ui.viewing_agent_id == "b"
    assert ui.saved_main_output == "main transcript"
    ui.exit_agent_view()
    assert ui.output_text == "main transcript"
