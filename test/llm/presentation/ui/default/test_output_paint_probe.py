"""The paint probe's screen end.

The probe is only as good as the place it is called from: the status line is
rebuilt on every render pass, so being asked for it *is* the pass that draws
the answer. `MockOutputUI` composes the real `UIOutput`, so what is proved here
is the app's call site, not a stand-in's.
"""

import logging

from zrb.llm.presentation.ui.base.paint_timing import paint_timing

from .test_output_status_bar import MockOutputUI


def test_a_render_pass_reports_the_answer_it_showed(caplog):
    ui = MockOutputUI()

    with caplog.at_level(logging.DEBUG):
        paint_timing.note_answer_appended(42)
        ui.get_status_bar_text()

    assert "Answer appended: 42 characters" in caplog.text
    assert "Answer painted" in caplog.text
