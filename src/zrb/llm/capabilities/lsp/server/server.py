"""LSP server process management and communication."""

import asyncio
import json
import os
from collections.abc import Iterator

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.lsp.configs import (
    LSP_SERVER_CONFIGS,
    LSPServerConfig,
    detect_available_lsp_servers,
    detect_language_from_file,
    get_lsp_config_for_file,
    lsp_server_configs,
)
from zrb.llm.capabilities.lsp.protocol import (
    JSONRPCMessage,
    LSPError,
    LSPProtocol,
    LSPServerError,
    LSPTimeoutError,
)
from zrb.llm.capabilities.lsp.server.operations import LSPServerOperations

__all__ = [
    "LSP_SERVER_CONFIGS",
    "LSPServerConfig",
    "LSPServer",
    "detect_available_lsp_servers",
    "detect_language_from_file",
    "get_lsp_config_for_file",
    "lsp_server_configs",
]


# Where a virtualenv keeps its executables: POSIX, then Windows.
_VENV_BIN_DIRS = ("bin", "Scripts")

# Bounds so a malformed stream or a long session cannot grow memory unchecked.
_MAX_HEADER_BYTES = 16 * 1024
_MAX_MESSAGE_BYTES = 32 * 1024 * 1024
_MAX_DIAGNOSTICS = 512


class LSPServer(LSPServerOperations):
    """Manages communication with an LSP server process."""

    def __init__(
        self,
        config: LSPServerConfig,
        root_path: str,
    ):
        self.config = config
        self.root_path = root_path
        self.process: asyncio.subprocess.Process | None = None
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.request_id = 0
        self.pending_requests: dict[str | int, asyncio.Future] = {}
        self.initialized = False
        self._read_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        # Push diagnostics (most servers lack pull), cached per URI as
        # (version_or_None, diagnostics). The version lets get_diagnostics
        # reject a late publish for an older didChange; unversioned publishes
        # are best-effort. _open_files marks files already sent didOpen.
        self._diagnostics: dict[str, tuple[int | None, list[dict]]] = {}
        self._open_files: set[str] = set()
        self._versions: dict[str, int] = {}

    @property
    def is_alive(self) -> bool:
        """Check if the server process is alive and its read loop is running."""
        return (
            self.process is not None
            and self.process.returncode is None
            and self._read_task is not None
            and not self._read_task.done()
        )

    @property
    def open_files(self) -> set[str]:
        """URIs this server has sent `textDocument/didOpen` for."""
        return self._open_files

    @property
    def diagnostics(self) -> dict[str, "tuple[int | None, list[dict]]"]:
        """Cached push-diagnostics per URI, keyed by `(version, diagnostics)`."""
        return self._diagnostics

    async def start(self) -> bool:
        """Start the LSP server process."""
        if self.is_alive:
            return True

        try:
            self.process = await asyncio.create_subprocess_exec(
                *self.config.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.root_path,
                env=_project_environment(self.root_path),
            )

            self.reader = self.process.stdout
            self.writer = self.process.stdin

            self._read_task = asyncio.create_task(self._read_loop())
            # A full stderr pipe would block a verbose server and stall requests.
            self._stderr_task = asyncio.create_task(self._drain_stderr())

            await self._has_initialized()

            zrb_print(
                f"  ✓ LSP server '{self.config.name}' started for {self.root_path}",
                plain=True,
            )
            return True

        except FileNotFoundError:
            zrb_print(f"  ✗ LSP server '{self.config.name}' not found", plain=True)
            return False
        except Exception as e:
            zrb_print(
                f"  ✗ Failed to start LSP server '{self.config.name}': {e}", plain=True
            )
            # _has_initialized() may fail after spawn; don't leak the process.
            if self.process is not None:
                try:
                    await self.stop()
                except Exception as stop_error:
                    CFG.LOGGER.debug(
                        f"LSP cleanup after failed start also failed: {stop_error}"
                    )
            return False

    async def stop(self):
        """Stop the LSP server process."""
        for task in (self._read_task, self._stderr_task):
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        if self.process:
            try:
                if self.writer:
                    await self._send_shutdown_and_exit()

            except Exception as e:
                CFG.LOGGER.debug(f"LSP graceful exit failed; forcing terminate: {e}")

            finally:
                try:
                    self.process.terminate()
                    await asyncio.wait_for(
                        self.process.wait(),
                        timeout=CFG.LLM_SHELL_KILL_WAIT_TIMEOUT / 1000,
                    )
                except asyncio.TimeoutError:
                    self.process.kill()
                    # Reap while the loop is alive, or loop close logs
                    # "Loop <...> that handles pid N is closed".
                    try:
                        await asyncio.wait_for(
                            self.process.wait(),
                            timeout=CFG.LLM_SHELL_KILL_WAIT_TIMEOUT / 1000,
                        )
                    except asyncio.TimeoutError:
                        pass
                finally:
                    self.process = None
                    self.writer = None
                    self.reader = None
                    self.initialized = False

    def path_to_uri(self, path: str) -> str:
        """Convert file path to URI, matching the encoding used for lookups."""
        return LSPProtocol.create_text_document_identifier(path)["uri"]

    async def _send_shutdown_and_exit(self) -> None:
        """Ask the server to exit, then close our end even if a write fails."""
        writer = self.writer
        if writer is None:
            return
        try:
            for message in (
                JSONRPCMessage.create_request("shutdown", None, self._next_id()),
                JSONRPCMessage.create_notification("exit"),
            ):
                writer.write(
                    JSONRPCMessage.create_content_length_header(message).encode()
                )
                await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError as e:
                CFG.LOGGER.debug(f"LSP writer close failed: {e}")

    async def _has_initialized(self) -> bool:
        """Send initialize request to the server."""
        params = JSONRPCMessage.create_request(
            "initialize",
            self._initialize_params(),
            self._next_id(),
        )

        result = await self._send_request_raw(params)
        if result is not None:
            initialized = JSONRPCMessage.create_notification("initialized")
            await self._send_notification_raw(initialized)
            self.initialized = True
            return True
        return False

    def _initialize_params(self) -> dict:
        """The `initialize` params; `initializationOptions` is omitted, not null,
        when unset, since some servers reject null."""
        params: dict = {
            "processId": None,
            "rootUri": self.path_to_uri(self.root_path),
            "capabilities": LSPProtocol.CAPABILITIES,
            "clientInfo": LSPProtocol.CLIENT_INFO,
        }
        if self.config.initialization_options is not None:
            params["initializationOptions"] = self.config.initialization_options
        return params

    def _next_id(self) -> int:
        """Get next request ID."""
        self.request_id += 1
        return self.request_id

    async def _send_request_raw(self, message: str) -> dict | None:
        """Send a raw JSON-RPC request and wait for response."""
        if not self.writer:
            return None

        future = asyncio.Future()
        request_id = json.loads(message).get("id")
        self.pending_requests[request_id] = future

        try:
            self.writer.write(
                JSONRPCMessage.create_content_length_header(message).encode()
            )
            await self.writer.drain()

            result = await asyncio.wait_for(future, timeout=self.config.timeout)
            return result
        except asyncio.TimeoutError:
            self.pending_requests.pop(request_id, None)
            raise LSPTimeoutError(
                f"Request {request_id} timed out after {self.config.timeout}s"
            )
        except Exception as e:
            self.pending_requests.pop(request_id, None)
            raise e

    async def _send_notification_raw(self, message: str):
        """Send a raw JSON-RPC notification (no response expected)."""
        if not self.writer:
            return

        self.writer.write(JSONRPCMessage.create_content_length_header(message).encode())
        await self.writer.drain()

    async def _read_loop(self):
        """Background task to read responses from the server.

        Buffers bytes and decodes only whole bodies: ``Content-Length`` is a byte
        count, and a multi-byte character can straddle a ``read()`` boundary.
        When the stream ends or is malformed, every pending request fails at once
        instead of waiting out its timeout, and the server stops reporting alive.
        """
        buffer = bytearray()
        try:
            while self.reader:
                data = await self.reader.read(4096)
                if not data:
                    break
                buffer.extend(data)
                for body in _pop_frames(buffer):
                    self._handle_message(body.decode("utf-8", errors="replace"))
        except asyncio.CancelledError:
            pass
        except Exception as e:
            zrb_print(f"  LSP read error: {e}", plain=True)
        finally:
            self._fail_pending_requests()

    def _fail_pending_requests(self) -> None:
        """Mark the server uninitialized and fail every in-flight request."""
        self.initialized = False
        pending = list(self.pending_requests.values())
        self.pending_requests.clear()
        for future in pending:
            if not future.done():
                future.set_exception(
                    LSPError(f"LSP server '{self.config.name}' stopped responding")
                )

    async def _drain_stderr(self):
        """Continuously discard the server's stderr so its pipe never fills."""
        stderr = self.process.stderr if self.process else None
        if stderr is None:
            return
        while True:
            try:
                data = await stderr.read(4096)
                if not data:
                    break
            except asyncio.CancelledError:
                break
            except Exception:
                break

    def _handle_message(self, body: str):
        """Handle a parsed JSON-RPC message."""
        try:
            msg = json.loads(body)

            # A message with a method is a notification or a request from the
            # server; its id, if any, is the server's own and says nothing
            # about the client's pending requests.
            if "method" in msg:
                method = msg["method"]
                params = msg.get("params", {})
                if method == "textDocument/publishDiagnostics":
                    uri = params.get("uri")
                    if uri:
                        # Servers publish the complete set per pass, so
                        # overwrite; the optional version rejects stale ones.
                        version = params.get("version")
                        self._diagnostics.pop(uri, None)  # re-insert as newest
                        self._diagnostics[uri] = (
                            version,
                            params.get("diagnostics") or [],
                        )
                        while len(self._diagnostics) > _MAX_DIAGNOSTICS:
                            del self._diagnostics[next(iter(self._diagnostics))]

            elif "id" in msg:
                request_id = msg["id"]
                future = self.pending_requests.pop(request_id, None)
                if future and not future.done():
                    if "error" in msg:
                        error = msg["error"]
                        future.set_exception(
                            LSPServerError(
                                error.get("code", -1),
                                error.get("message", "Unknown error"),
                                error.get("data"),
                            )
                        )
                    elif "result" in msg:
                        future.set_result(msg["result"])

        except json.JSONDecodeError:
            pass
        except Exception as e:
            zrb_print(f"  LSP message handling error: {e}", plain=True)


def _pop_frames(buffer: bytearray) -> Iterator[bytes]:
    """Yield and remove each complete LSP message body at the head of *buffer*.

    Raises ``LSPError`` on a header the stream cannot recover from: oversized,
    without a usable ``Content-Length``, or announcing an out-of-range body.
    """
    while True:
        header_end = buffer.find(b"\r\n\r\n")
        if header_end == -1:
            if len(buffer) > _MAX_HEADER_BYTES:
                raise LSPError(f"LSP header exceeds {_MAX_HEADER_BYTES} bytes")
            return
        if header_end > _MAX_HEADER_BYTES:
            raise LSPError(f"LSP header exceeds {_MAX_HEADER_BYTES} bytes")
        length = _content_length(bytes(buffer[:header_end]))
        if not 0 <= length <= _MAX_MESSAGE_BYTES:
            raise LSPError(f"Invalid LSP Content-Length: {length}")
        body_start = header_end + 4
        body_end = body_start + length
        if len(buffer) < body_end:
            return
        body = bytes(buffer[body_start:body_end])
        del buffer[:body_end]
        yield body


def _content_length(header: bytes) -> int:
    """The `Content-Length` value of a raw header block."""
    for line in header.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            return int(line.split(b":", 1)[1].strip())
    raise LSPError("LSP message header carries no Content-Length field")


def _project_environment(root_path: str) -> dict[str, str] | None:
    """zrb's environment with the project's `.venv` first on `PATH`, or None.

    A Python server resolves imports against the `python` it finds on `PATH`.
    zrb installed with pipx or uv carries its own interpreter, so without this
    every import of the project under edit reads as unresolved.
    """
    venv_dir = os.path.join(root_path, ".venv")
    for bin_name in _VENV_BIN_DIRS:
        bin_dir = os.path.join(venv_dir, bin_name)
        if os.path.isdir(bin_dir):
            env = dict(os.environ)
            env["PATH"] = os.pathsep.join(
                part for part in (bin_dir, env.get("PATH", "")) if part
            )
            env["VIRTUAL_ENV"] = venv_dir
            return env
    return None
