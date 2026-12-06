"""Pasting into the prompt: where the bytes land, and what they attach.

Two ways in, pinned here. `Ctrl-V` reads the system clipboard for an image and
refuses one too large to decode safely. A bracketed paste arrives from the
terminal as a single event and can carry a file path, a PDF or plain text: a
path attaches, an unreadable file or a second copy of an already-attached image
is reported instead of silently added, and text lands in the input field even
while focus sits on the read-only output pane. Neither path is allowed to leak
a paste into the buffer that had focus.
"""

import asyncio
import io
import os
from collections import deque
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys

from .keybindings_support import MockUI, create_mock_event, trigger_binding


@pytest.fixture
def mock_ui():
    return MockUI()


@pytest.fixture
def key_bindings():
    return KeyBindings()


@pytest.fixture
def setup_bindings(mock_ui, key_bindings):
    llm_task = MagicMock()
    mock_ui.setup_app_keybindings(key_bindings, llm_task)
    return key_bindings


@pytest.mark.asyncio
async def test_ctrl_v_no_image_no_hint(mock_ui, setup_bindings):
    event = create_mock_event()

    with patch(
        "zrb.util.clipboard.get_clipboard_image", new_callable=AsyncMock
    ) as mock_get_img:
        with patch("zrb.util.clipboard.missing_tool_hint") as mock_hint:
            with patch("prompt_toolkit.application.get_app") as mock_get_app:
                mock_get_img.return_value = None
                mock_hint.return_value = None

                app_mock = MagicMock()
                mock_get_app.return_value = app_mock

                trigger_binding(setup_bindings, "c-v", event)

                # Wait for background task
                assert len(mock_ui.background_tasks) == 1
                await list(mock_ui.background_tasks)[0]

                app_mock.layout.focus.assert_called_with(mock_ui.input_field)
                mock_ui.input_field.buffer.paste_clipboard_data.assert_called_with(
                    "pasted_text"
                )


@pytest.mark.asyncio
async def test_ctrl_v_refuses_an_image_too_large_to_decode(
    mock_ui, setup_bindings, monkeypatch
):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(buf, format="PNG")
    monkeypatch.setattr("zrb.llm.contracts.util.image_scale.MAX_DECODE_PIXELS", 100)
    with patch(
        "zrb.util.clipboard.get_clipboard_image", new_callable=AsyncMock
    ) as mock_get_img:
        mock_get_img.return_value = buf.getvalue()
        trigger_binding(setup_bindings, "c-v", create_mock_event())
        await list(mock_ui.background_tasks)[0]

    assert mock_ui.pending_attachments == []
    assert any("too large to decode safely" in out for out in mock_ui.outputs)


def _paste(key_bindings, data):
    # lazy: heavy third-party
    from prompt_toolkit.keys import Keys

    event = create_mock_event()
    event.data = data
    trigger_binding(key_bindings, Keys.BracketedPaste, event)
    return event


def test_bracketed_paste_of_a_file_path_attaches_it(mock_ui, setup_bindings, tmp_path):
    image = tmp_path / "pasted-image.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")

    _paste(setup_bindings, f"{image}\r\n")

    mock_ui.input_field.buffer.insert_text.assert_not_called()
    assert len(mock_ui.pending_attachments) == 1
    assert mock_ui.pending_attachments[0].media_type == "image/png"
    assert any("Attached: pasted-image.png" in o for o in mock_ui.outputs)


def test_bracketed_paste_of_an_unreadable_file_reports_it(
    mock_ui, setup_bindings, tmp_path
):
    image = tmp_path / "fake.png"
    image.write_bytes(b"not a png")

    _paste(setup_bindings, str(image))

    mock_ui.input_field.buffer.insert_text.assert_not_called()
    assert mock_ui.pending_attachments == []
    assert any("doesn't look like image/png" in o for o in mock_ui.outputs)


def test_bracketed_paste_of_text_goes_to_the_input_field(mock_ui, setup_bindings):
    # Focus may be on the read-only output pane; the paste still lands in input.
    event = _paste(setup_bindings, "line one\r\nline two\r")

    event.app.layout.focus.assert_called_once_with(mock_ui.input_field)
    mock_ui.input_field.buffer.insert_text.assert_called_once_with(
        "line one\nline two\n"
    )
    event.current_buffer.insert_text.assert_not_called()
    assert mock_ui.pending_attachments == []


def test_bracketed_paste_of_a_pdf_reaches_the_prompt_as_its_text(
    mock_ui, setup_bindings, tmp_path
):
    from zrb.llm.engine.agent.run.prompt_content import get_prompt_content

    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    mock_ui.submit_attachment = MagicMock(
        side_effect=mock_ui.pending_attachments.append
    )

    _paste(setup_bindings, str(pdf))
    with patch(
        "zrb.llm.contracts.util.attachment.extract_pdf_text", return_value="report text"
    ):
        content = get_prompt_content("hi", mock_ui.pending_attachments, print)

    mock_ui.submit_attachment.assert_called_once_with(str(pdf))
    assert content == ["hi", "report text"]


def test_bracketed_paste_of_the_same_image_twice_attaches_it_once(
    mock_ui, setup_bindings, tmp_path
):
    image = tmp_path / "pasted-image.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")

    _paste(setup_bindings, str(image))
    _paste(setup_bindings, str(image))

    assert len(mock_ui.pending_attachments) == 1
    assert any("Already attached: pasted-image.png" in o for o in mock_ui.outputs)


def test_bracketed_paste_of_an_image_queued_by_attach_is_not_added(
    mock_ui, setup_bindings, tmp_path
):
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    mock_ui.pending_attachments.append(str(image))

    _paste(setup_bindings, str(image))

    assert mock_ui.pending_attachments == [str(image)]
    assert any("Already attached: photo.png" in o for o in mock_ui.outputs)


def test_enter_with_multiline_queued_paste_keys_inserts_newline(
    mock_ui, setup_bindings
):
    event = create_mock_event("line one")
    event.app.key_processor.input_queue = deque(
        [KeyPress("l", "l"), KeyPress(Keys.ControlM, "\r"), KeyPress("x", "x")]
    )

    trigger_binding(setup_bindings, "c-m", event)

    event.current_buffer.insert_text.assert_called_once_with("\n")
    mock_ui.submit_user_message.assert_not_called()


def test_enter_with_single_line_typeahead_still_submits(mock_ui, setup_bindings):
    # Ordinary typeahead (`first` + Enter + `second`) is not a paste payload.
    event = create_mock_event("first")
    event.app.key_processor.input_queue = deque([KeyPress(ch, ch) for ch in "second"])

    trigger_binding(setup_bindings, "c-m", event)

    event.current_buffer.insert_text.assert_not_called()
    mock_ui.submit_user_message.assert_called_once()


@pytest.mark.parametrize(
    "queued_key",
    [
        KeyPress(Keys.Vt100MouseEvent, "\x1b[<0;1;1M"),
        KeyPress(Keys.CPRResponse, "\x1b[1;1R"),
        KeyPress(Keys.Up, "\x1b[A"),
        KeyPress(Keys.Escape, "\x1b"),
        KeyPress(Keys.ControlC, "\x03"),
    ],
)
def test_enter_with_non_paste_queued_key_still_submits(
    mock_ui, setup_bindings, queued_key
):
    event = create_mock_event("hello")
    event.app.key_processor.input_queue = deque([queued_key])

    trigger_binding(setup_bindings, "c-m", event)

    event.current_buffer.insert_text.assert_not_called()
    mock_ui.submit_user_message.assert_called_once()


def test_enter_before_queued_linefeed_defers_newline_to_crlf_pair(
    mock_ui, setup_bindings
):
    event = create_mock_event("line one")
    event.app.key_processor.input_queue = deque(
        [KeyPress(Keys.ControlJ, "\n"), KeyPress("l", "l")]
    )

    trigger_binding(setup_bindings, "c-m", event)

    # The paired `c-j` keypress inserts the single `\n`; CR does not double it.
    event.current_buffer.insert_text.assert_not_called()
    mock_ui.submit_user_message.assert_not_called()


@pytest.mark.skipif(os.name == "nt", reason="select on pipe fd is POSIX-only")
def test_enter_with_unread_stdin_outside_paste_batch_still_submits(
    mock_ui, setup_bindings
):
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, b"\x1b[<0;1;1M")
        event = create_mock_event("hello")
        event.app.key_processor.input_queue = deque()
        event.app.input.stdin_reader.closed = False
        event.app.input.stdin_reader.stdin_fd = read_fd

        trigger_binding(setup_bindings, "c-m", event)

        event.current_buffer.insert_text.assert_not_called()
        mock_ui.submit_user_message.assert_called_once()
    finally:
        os.close(read_fd)
        os.close(write_fd)


@pytest.mark.asyncio
async def test_unbracketed_multiline_paste_stays_one_message_in_real_app(monkeypatch):
    from prompt_toolkit import Application
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.lexers import SimpleLexer
    from prompt_toolkit.output.vt100 import Vt100_Output

    from zrb.config.config import CFG
    from zrb.context.context import Context
    from zrb.context.shared_context import SharedContext
    from zrb.llm.presentation.ui.default.ui import UI

    # Wide enough to tolerate CI scheduling jitter between paced chunks.
    monkeypatch.setattr(CFG, "LLM_UI_PASTE_MERGE_WINDOW", 400, raising=False)
    ctx = Context(SharedContext(), "test", 0, "")
    llm_task = MagicMock(hook_manager=None, active_hook_manager=None)
    history_manager = MagicMock()
    history_manager.search.return_value = []
    ui = UI(
        ctx=ctx,
        output_lexer=SimpleLexer(),
        llm_task=llm_task,
        history_manager=history_manager,
    )
    received: list[str] = []
    got_message = asyncio.Event()

    async def fake_stream(task, msg, attachments=None):
        received.append(msg)
        got_message.set()

    ui.stream_ai_response = fake_stream
    out = Vt100_Output(io.StringIO(), lambda: Size(rows=40, columns=100))

    with (
        patch("prompt_toolkit.output.create_output", return_value=out),
        create_pipe_input() as inp,
    ):
        app = Application(
            layout=ui.application.layout,
            key_bindings=ui.application.key_bindings,
            input=inp,
            output=out,
            full_screen=True,
        )
        ui.keybindings_part.attach_to_application(app)
        loop_task = asyncio.create_task(ui.process_messages_loop())
        app_task = asyncio.create_task(app.run_async())
        try:
            await asyncio.sleep(0.05)

            # 1. Two-line unbracketed paste stays one editable draft.
            inp.send_text("line one\rline two")
            await asyncio.sleep(0.1)
            assert received == []
            assert ui.input_field.text == "line one\nline two"
            ui.input_field.buffer.reset()

            # 2. Multi-line paste with blank lines and slash text stays one draft.
            inp.send_text("first\r\rsecond\r/help\rthird")
            await asyncio.sleep(0.1)
            assert received == []
            assert ui.input_field.text == "first\n\nsecond\n/help\nthird"

            # Submitting that draft sends one message.
            got_message.clear()
            inp.send_text("\r")
            await asyncio.wait_for(got_message.wait(), timeout=5)
            assert received == ["first\n\nsecond\n/help\nthird"]
            received.clear()

            # 3. Ordinary typeahead (`first`, then Enter+`second`) still submits
            # `first` and leaves `second` as the next draft.
            got_message.clear()
            inp.send_text("first")
            await asyncio.sleep(0.05)
            inp.send_text("\rsecond")
            await asyncio.wait_for(got_message.wait(), timeout=5)
            assert received == ["first"]
            assert ui.input_field.text == "second"
            ui.input_field.buffer.reset()
            received.clear()

            # 4. CRLF paste does not double newlines.
            inp.send_text("alpha\r\nbeta\r\ngamma")
            await asyncio.sleep(0.1)
            assert received == []
            assert ui.input_field.text == "alpha\nbeta\ngamma"
            ui.input_field.buffer.reset()

            # 5. >1024-byte paste with CR right at byte 1024 stays one message.
            got_message.clear()
            big = ("a" * 1023 + "\r") + ("b" * 300 + "\r")
            inp.send_text(big)
            await asyncio.wait_for(got_message.wait(), timeout=5)
            assert received == ["a" * 1023 + "\n" + "b" * 300]
            received.clear()

            # 6. Paced line-by-line paste while idle merges into one turn.
            got_message.clear()
            inp.send_text("part 1\r")
            await asyncio.sleep(0.01)
            inp.send_text("part 2\r")
            await asyncio.sleep(0.01)
            inp.send_text("part 3\r")
            await asyncio.wait_for(got_message.wait(), timeout=5)
            await asyncio.sleep(0.05)
            assert received == ["part 1\npart 2\npart 3"]
        finally:
            loop_task.cancel()
            app.exit()
            await app_task
            try:
                await loop_task
            except asyncio.CancelledError:
                pass
