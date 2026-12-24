"""
Cross-platform clipboard image reading and text writing.

Priority order per platform:
  macOS   : Pillow ImageGrab  →  osascript fallback
  Windows : Pillow ImageGrab  (only option; shows hint if Pillow missing)
  WSL     : powershell.exe  →  wl-paste (multi-type)  →  xclip
  Linux   : wl-paste (Wayland, multi-type)  →  xclip (X11)
  Termux  : termux-clipboard-set  →  pyperclip  →  OSC 52
"""

from __future__ import annotations

import asyncio
import base64
import io
import os
import shutil
import subprocess
import sys
import tempfile

from zrb.util.platform import is_termux, is_wsl

# MIME types to try with wl-paste, in preference order.
# Windows clipboard images are often BMP/DIB, not PNG.
_WAYLAND_IMAGE_TYPES = ("image/png", "image/bmp", "image/jpeg", "image/tiff")
_CLIPBOARD_SUBPROCESS_TIMEOUT = 10.0


async def get_clipboard_image() -> bytes | None:
    """
    Try to read an image from the system clipboard.

    Returns raw PNG bytes if the clipboard contains an image, otherwise None.
    Never raises — errors are swallowed and None is returned.
    """
    try:
        if sys.platform == "darwin":
            return await _macos()
        if sys.platform == "win32":
            return _windows()
        return await _linux()
    except Exception:
        return None


def copy_text(text: str) -> bool:
    """Copy text to system clipboard.

    Tries the following in order, returning ``True`` on the first success:

    1. **Termux** — ``termux-clipboard-set`` (native Android clipboard).
    2. **pyperclip** — the project's existing clipboard backend (xclip /
       xsel / pbcopy / …).
    3. **OSC 52** — terminal escape that works over SSH when the terminal
       emulator supports it.

    Returns ``True`` if the text was successfully placed on the clipboard.
    """
    if is_termux() and _has_copied_with_termux(text):
        return True
    try:
        # lazy: heavy third-party
        import pyperclip

        pyperclip.copy(text)
        return True
    except Exception:
        return _has_copied_with_osc52(text)


def missing_tool_hint() -> str:
    """Return a short help string when clipboard image reading fails on Linux."""
    if sys.platform not in ("linux", "linux2"):
        return ""

    if is_wsl():
        return ""

    if os.environ.get("WAYLAND_DISPLAY"):
        if shutil.which("wl-paste") is None:
            return "  Install wl-clipboard (wl-paste) for clipboard image support.\n"
        return ""

    if shutil.which("xclip") is None:
        return "  Install xclip for clipboard image support.\n"
    return ""


def _grab_clipboard_png() -> bytes | None:
    """The clipboard image as PNG bytes through Pillow; `ImportError` without it."""
    # lazy: heavy third-party
    from PIL import ImageGrab

    img = ImageGrab.grabclipboard()
    # grabclipboard() returns an Image, a list of file paths, or None.
    if img is None or isinstance(img, list):
        return None
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def _macos() -> bytes | None:
    try:
        return await asyncio.to_thread(_grab_clipboard_png)
    except ImportError:
        return await _macos_osascript()


async def _macos_osascript() -> bytes | None:
    """Fallback: dump clipboard PNG via AppleScript when Pillow is absent."""
    # Unique per call: a fixed name would hand back a stale image from an
    # earlier run whenever AppleScript writes nothing.
    fd, tmp = tempfile.mkstemp(prefix="zrb_clipboard_img", suffix=".png")
    os.close(fd)
    script = (
        "try\n"
        "  set imgData to (the clipboard as \u00abclass PNGf\u00bb)\n"
        f'  set f to open for access POSIX file "{tmp}" with write permission\n'
        "  write imgData to f\n"
        "  close access f\n"
        "on error\n"
        "  try\n"
        f'    close access POSIX file "{tmp}"\n'
        "  end try\n"
        "end try"
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            "osascript",
            "-e",
            script,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        result = await _communicate_with_timeout(proc)
        if result is None:
            return None
        with open(tmp, "rb") as fh:
            data = fh.read()
    except OSError:
        # Missing osascript, or it wrote nothing.
        data = b""
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return data or None


def _windows() -> bytes | None:
    try:
        return _grab_clipboard_png()
    except ImportError:
        return None  # Pillow is required on Windows; handled by caller


async def _linux() -> bytes | None:
    # WSL: PowerShell has direct access to the Windows clipboard — most reliable.
    if is_wsl():
        data = await _wsl_powershell()
        if data is not None:
            return data

    if os.environ.get("WAYLAND_DISPLAY"):
        # Try each MIME type; Windows clipboard images may not be PNG-typed.
        for mime_type in _WAYLAND_IMAGE_TYPES:
            data = await _run(["wl-paste", "--no-newline", "--type", mime_type])
            if data is not None:
                if mime_type != "image/png":
                    data = _to_png(data)
                if data:
                    return data

    return await _run(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"])


async def _wsl_powershell() -> bytes | None:
    """Read image from Windows clipboard via powershell.exe.

    PowerShell is always available in WSL2 and has native access to the
    Windows clipboard, regardless of WAYLAND_DISPLAY / DISPLAY state.
    """
    script = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "$img=[System.Windows.Forms.Clipboard]::GetImage();"
        "if($img){"
        "$ms=New-Object System.IO.MemoryStream;"
        "$img.Save($ms,[System.Drawing.Imaging.ImageFormat]::Png);"
        "[Console]::OpenStandardOutput().Write($ms.ToArray(),0,$ms.Length)"
        "}"
    )
    for ps in ("powershell.exe", "pwsh.exe"):
        data = await _run([ps, "-NoProfile", "-NonInteractive", "-Command", script])
        if data:
            return data
    return None


def _to_png(data: bytes) -> bytes | None:
    """Convert arbitrary image bytes (e.g. BMP) to PNG using Pillow if available."""
    try:
        # lazy: heavy third-party
        from PIL import Image

        img = Image.open(io.BytesIO(data))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


async def _run(cmd: list[str]) -> bytes | None:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        result = await _communicate_with_timeout(proc)
        if result is None:
            return None
        stdout, _ = result
        if proc.returncode == 0 and stdout:
            return stdout
        return None
    except FileNotFoundError:
        return None


async def _communicate_with_timeout(
    proc: "asyncio.subprocess.Process",
    timeout: float = _CLIPBOARD_SUBPROCESS_TIMEOUT,
) -> tuple[bytes, bytes] | None:
    """Await ``proc.communicate()`` up to *timeout*, cleaning up on timeout/cancel."""
    try:
        return await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        await _kill_and_reap(proc)
        return None
    except asyncio.CancelledError:
        await _kill_and_reap(proc)
        raise


async def _kill_and_reap(proc: "asyncio.subprocess.Process") -> None:
    """Kill *proc* if still alive, reap it briefly, and close its transport."""
    try:
        try:
            if proc.returncode is None:
                proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except (TimeoutError, OSError):
            pass
    finally:
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            transport.close()


def _has_copied_with_termux(text: str) -> bool:
    try:
        # Text goes over stdin, not argv: a copied transcript easily exceeds
        # ARG_MAX, which would fail the whole copy with E2BIG. The 3s
        # ceiling blocks the caller: `copy_text` is sync all the way up to
        # the /copy command handler.
        proc = subprocess.run(
            ["termux-clipboard-set"],
            input=text.encode("utf-8"),
            timeout=3,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _has_copied_with_osc52(text: str) -> bool:
    # Works over SSH when the terminal emulator (iTerm2, GNOME Terminal, etc.)
    # supports it.
    if not sys.stdout.isatty():
        return False
    try:
        _write_osc52(text)
        return True
    except Exception:
        return False


def _write_osc52(text: str) -> None:
    """Send clipboard content via OSC 52 escape sequence.

    The terminal emulator on the *local* machine handles the clipboard,
    so this works over SSH. Tmux and screen need a passthrough wrapper.
    """
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    tmux = os.environ.get("TMUX")
    screen = os.environ.get("TERM") == "screen"
    if tmux:
        sys.stdout.write(f"\x1bPtmux;\x1b\x1b]52;c;{encoded}\x07\x1b\\")
    elif screen:
        sys.stdout.write(f"\x1bP\x1b]52;c;{encoded}\x07\x1b\\")
    else:
        sys.stdout.write(f"\x1b]52;c;{encoded}\x07")
    sys.stdout.flush()
