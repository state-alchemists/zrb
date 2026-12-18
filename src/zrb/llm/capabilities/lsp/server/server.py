"""LSP server process management and communication."""

import asyncio
import json
import os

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
        """Check if the server process is alive."""
        return self.process is not None and self.process.returncode is None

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

            await self._initialize()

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
            # _initialize() may fail after spawn; don't leak the process.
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
                    shutdown_msg = JSONRPCMessage.create_request(
                        "shutdown", None, self._next_id()
                    )
                    self.writer.write(
                        JSONRPCMessage.create_content_length_header(
                            shutdown_msg
                        ).encode()
                    )
                    await self.writer.drain()

                if self.writer:
                    exit_msg = JSONRPCMessage.create_notification("exit")
                    self.writer.write(
                        JSONRPCMessage.create_content_length_header(exit_msg).encode()
                    )
                    await self.writer.drain()
                    self.writer.close()
                    await self.writer.wait_closed()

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
                    self.initialized = False

    def path_to_uri(self, path: str) -> str:
        """Convert file path to URI, matching the encoding used for lookups."""
        return LSPProtocol.create_text_document_identifier(path)["uri"]

    async def _initialize(self) -> bool:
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
        """
        if not self.reader:
            return

        buffer = b""
        while True:
            try:
                data = await self.reader.read(4096)
                if not data:
                    break
                buffer += data

                while b"\r\n\r\n" in buffer:
                    header_end = buffer.index(b"\r\n\r\n")
                    header = buffer[:header_end]
                    body_start = header_end + 4

                    content_length = 0
                    for line in header.split(b"\r\n"):
                        if line.lower().startswith(b"content-length:"):
                            content_length = int(line.split(b":", 1)[1].strip())
                            break

                    if len(buffer) >= body_start + content_length:
                        body = buffer[body_start : body_start + content_length]
                        buffer = buffer[body_start + content_length :]
                        self._handle_message(body.decode("utf-8"))
                    else:
                        break

            except asyncio.CancelledError:
                break
            except Exception as e:
                zrb_print(f"  LSP read error: {e}", plain=True)
                break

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
                        self._diagnostics[uri] = (
                            version,
                            params.get("diagnostics") or [],
                        )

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
