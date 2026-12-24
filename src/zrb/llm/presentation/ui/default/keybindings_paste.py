"""Paste handling for the default `UI`'s key bindings.

`UIPaste` turns a clipboard image or a bracketed paste into an attachment, and
types any other paste into the input field.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from zrb.llm.contracts.util.attachment import (
    get_media_type,
    get_pasted_attachment_paths,
    normalize_attachments,
)
from zrb.llm.contracts.util.image_scale import scale_image_bytes
from zrb.util.cli.style import stylize_error, stylize_muted

if TYPE_CHECKING:
    from prompt_toolkit.clipboard import Clipboard
    from prompt_toolkit.key_binding import KeyPressEvent

    from zrb.llm.presentation.ui.default.ui import UI


class UIPaste:
    """Handles Ctrl+V, Esc+V and bracketed pastes for the default UI."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui

    async def paste_from_clipboard(self, clipboard: Clipboard) -> None:
        """Paste an image from the clipboard, or fall back to text."""
        # lazy: tests patch `zrb.util.clipboard.get_clipboard_image`
        # at the source path; hoisting would bind the name at
        # module-load and bypass the mock.
        from zrb.util.clipboard import get_clipboard_image, missing_tool_hint

        ui = self._ui
        img_bytes = await get_clipboard_image()
        if img_bytes is not None:
            self._attach_clipboard_image(img_bytes)
            return
        hint = missing_tool_hint()
        if hint:
            ui.append_to_output(stylize_error(f"\n  ❌ No image in clipboard.\n{hint}"))
            ui.invalidate_ui()
        elif clipboard:
            # Target input_field: focus may be on the read-only output pane.
            # lazy: heavy third-party
            from prompt_toolkit.application import get_app

            get_app().layout.focus(ui.input_field)
            ui.input_field.buffer.paste_clipboard_data(clipboard.get_data())

    def paste_bracketed(self, event: "KeyPressEvent") -> None:
        """Attach a paste of file paths; insert any other paste as text.

        iTerm2 answers Cmd+V on a clipboard image with "Save to Temp File and
        Paste Path", and dragging a file into a terminal pastes its path.
        """
        # The line-ending normalization prompt_toolkit's own binding does.
        data = event.data.replace("\r\n", "\n").replace("\r", "\n")
        paths = get_pasted_attachment_paths(data)
        if paths is None:
            # Target input_field: focus may be on the read-only output pane.
            event.app.layout.focus(self._ui.input_field)
            self._ui.input_field.buffer.insert_text(data)
            return
        for path in paths:
            self._attach_pasted_path(path)
        self._ui.display.invalidate_ui()

    def _attach_clipboard_image(self, img_bytes: bytes) -> None:
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.contracts.types import BinaryContent

        ui = self._ui
        scaled = scale_image_bytes(img_bytes, media_type="image/png")
        if scaled.rejected is not None:
            ui.append_to_output(
                stylize_error(f"\n  ❌ Clipboard image {scaled.rejected}.\n")
            )
            ui.invalidate_ui()
            return
        ui.pending_attachments.append(
            BinaryContent(data=scaled.data, media_type=scaled.media_type)
        )
        size_kb = scaled.final_bytes / 1024
        if scaled.scaled:
            saved_kb = scaled.saved_bytes / 1024
            msg = (
                f"\n  📸 Image pasted from clipboard ({size_kb:.1f} KB, "
                f"scaled — saved {saved_kb:.1f} KB)\n"
            )
        else:
            msg = f"\n  📸 Image pasted from clipboard ({size_kb:.1f} KB)\n"
        ui.append_to_output(stylize_muted(msg))
        ui.invalidate_ui()

    def _attach_pasted_path(self, path: str) -> None:
        """Queue one pasted file the way `/attach` does.

        An image is read now, not at submit: iTerm2's pasted image is a temp
        file that may be cleaned up first. Anything else stays a path, since
        submit normalizes again and would read a PDF's extracted text as one.
        """
        ui = self._ui
        media_type = get_media_type(path) or ""
        if not media_type.startswith("image/"):
            ui.submit_attachment(path)
            return

        def report_error(message: str) -> None:
            ui.append_to_output(stylize_error(f"\n  ❌ {message}\n"))

        name = os.path.basename(path)
        # `/attach` queues the path itself; a paste of it is the same file.
        if path in ui.pending_attachments:
            ui.append_to_output(stylize_error(f"\n  📎 Already attached: {name}\n"))
            return
        for attachment in normalize_attachments([path], print_fn=report_error):
            # Same bytes, same image: rejected like `/attach`'s repeated path.
            if attachment in ui.pending_attachments:
                ui.append_to_output(stylize_error(f"\n  📎 Already attached: {name}\n"))
                continue
            ui.pending_attachments.append(attachment)
            ui.append_to_output(stylize_muted(f"\n  📎 Attached: {name}\n"))
