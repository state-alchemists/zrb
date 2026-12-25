import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.lsp.configs import LSPServerConfig
from zrb.llm.capabilities.lsp.protocol import LSPError, LSPServerError, LSPTimeoutError
from zrb.llm.capabilities.lsp.server.server import LSPServer


@pytest.fixture
def mock_config():
    return LSPServerConfig(
        name="test-lsp",
        language_ids=["python"],
        file_extensions=[".py"],
        command=["python", "-m", "pylsp"],
    )


@pytest.fixture
def lsp_server(mock_config):
    return LSPServer(config=mock_config, root_path="/test")


@pytest.mark.asyncio
async def test_start_when_alive_is_noop(lsp_server):
    "A second start() while the process is alive short-circuits."
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    with patch("asyncio.create_subprocess_exec") as mock_exec:
        mock_exec.return_value = _queued_subprocess(queue)
        assert await lsp_server.start() is True
        assert await lsp_server.start() is True
        mock_exec.assert_called_once()
    await lsp_server.stop()


@pytest.mark.asyncio
async def test_start_missing_executable_returns_false(lsp_server):
    with patch("asyncio.create_subprocess_exec", side_effect=FileNotFoundError):
        assert await lsp_server.start() is False
    assert lsp_server.process is None


@pytest.mark.asyncio
async def test_start_failure_with_stop_error_returns_false(lsp_server):
    lsp_server.config.timeout = 1
    proc = MagicMock()
    proc.returncode = None
    proc.stdout = AsyncMock()
    proc.stdout.read.return_value = b""
    proc.stderr = None
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.wait = AsyncMock()
    with (
        patch("asyncio.create_subprocess_exec", return_value=proc),
        patch.object(
            lsp_server, "stop", AsyncMock(side_effect=RuntimeError("stop boom"))
        ),
    ):
        assert await lsp_server.start() is False
    assert lsp_server.process is proc


@pytest.mark.asyncio
async def test_stop_force_kills_when_terminate_times_out(lsp_server, monkeypatch):
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    proc = _queued_subprocess(queue)

    async def hang(*args):
        await asyncio.sleep(30)

    proc.wait = AsyncMock(side_effect=hang)
    proc.stderr = AsyncMock()
    proc.stderr.read = AsyncMock(side_effect=hang)

    with patch("asyncio.create_subprocess_exec", return_value=proc):
        assert await lsp_server.start() is True

    monkeypatch.setattr(CFG, "LLM_SHELL_KILL_WAIT_TIMEOUT", 100)
    await lsp_server.stop()
    proc.kill.assert_called_once()
    assert lsp_server.process is None
    assert lsp_server.initialized is False


async def _launch_env(root_path):
    """The `env` the server process was launched with, from *root_path*."""
    server = LSPServer(
        config=LSPServerConfig(
            name="test-lsp",
            language_ids=["python"],
            file_extensions=[".py"],
            command=["python", "-m", "pylsp"],
        ),
        root_path=str(root_path),
    )
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    with patch("asyncio.create_subprocess_exec") as mock_exec:
        mock_exec.return_value = _queued_subprocess(queue)
        assert await server.start() is True
    await server.stop()
    return mock_exec.call_args.kwargs["env"]


@pytest.mark.asyncio
async def test_start_puts_the_project_venv_first_on_path(tmp_path, monkeypatch):
    """A Python server resolves imports with the `python` on its PATH; zrb
    installed with pipx would otherwise lend it an interpreter without the
    project's packages."""
    monkeypatch.setenv("PATH", "/usr/bin")
    bin_dir = tmp_path / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    env = await _launch_env(tmp_path)
    assert env["PATH"].split(os.pathsep) == [str(bin_dir), "/usr/bin"]
    assert env["VIRTUAL_ENV"] == str(tmp_path / ".venv")


@pytest.mark.asyncio
async def test_start_finds_a_windows_venv(tmp_path):
    scripts_dir = tmp_path / ".venv" / "Scripts"
    scripts_dir.mkdir(parents=True)
    env = await _launch_env(tmp_path)
    assert env["PATH"].split(os.pathsep)[0] == str(scripts_dir)


@pytest.mark.asyncio
async def test_start_without_a_venv_inherits_the_environment(tmp_path):
    assert await _launch_env(tmp_path) is None


@pytest.mark.asyncio
async def test_start_in_a_worktree_hands_a_python_server_its_own_source(tmp_path):
    """The worktree's editable install points at the main checkout, so its own
    `src` must lead the import path or new symbols read as unresolved."""
    gitdir = tmp_path / "main" / ".git" / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..")
    worktree = tmp_path / "wt"
    (worktree / "src").mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {gitdir}")
    env = await _launch_env(worktree)
    assert env["PYTHONPATH"].split(os.pathsep)[0] == str(worktree / "src")


@pytest.mark.asyncio
async def test_initialize_null_result_leaves_server_uninitialized(lsp_server):
    queue = asyncio.Queue()
    queue.put_nowait(_frame({"jsonrpc": "2.0", "id": 1, "result": None}))
    with patch("asyncio.create_subprocess_exec") as mock_exec:
        mock_exec.return_value = _queued_subprocess(queue)
        assert await lsp_server.start() is True
    assert lsp_server.initialized is False
    await lsp_server.stop()


@pytest.mark.asyncio
async def test_initialize_sends_config_initialization_options(lsp_server):
    """`LSPServerConfig.initialization_options` must reach the `initialize`
    request — a config field nothing reads is a lie."""
    options = {"python": {"analysis": {"typeCheckingMode": "strict"}}}
    lsp_server.config.initialization_options = options
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    proc = _queued_subprocess(queue)
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        assert await lsp_server.start() is True
    initialize = next(
        m for m in _sent_requests(proc) if m.get("method") == "initialize"
    )
    assert initialize["params"]["initializationOptions"] == options
    await lsp_server.stop()


@pytest.mark.asyncio
async def test_initialize_omits_initialization_options_when_unset(lsp_server):
    "No options configured means no key at all: an explicit null is rejected"
    assert lsp_server.config.initialization_options is None
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    proc = _queued_subprocess(queue)
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        assert await lsp_server.start() is True
    initialize = next(
        m for m in _sent_requests(proc) if m.get("method") == "initialize"
    )
    assert "initializationOptions" not in initialize["params"]
    await lsp_server.stop()


@pytest.mark.asyncio
async def test_read_loop_exits_without_stdout(lsp_server):
    lsp_server.config.timeout = 1
    proc = MagicMock()
    proc.returncode = None
    proc.stdout = None
    proc.stderr = None
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.wait = AsyncMock()
    proc.wait_closed = AsyncMock()
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        assert await lsp_server.start() is False
    assert lsp_server.process is None


@pytest.mark.asyncio
async def test_read_loop_breaks_on_eof(lsp_server):
    init_payload = _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    chunks = iter([init_payload, b""])

    async def read_chunks(n=-1):
        return next(chunks, b"")

    proc = MagicMock()
    proc.returncode = None
    proc.stdout = AsyncMock()
    proc.stdout.read.side_effect = read_chunks
    proc.stderr = AsyncMock()
    proc.stderr.read = AsyncMock(return_value=b"")
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.wait = AsyncMock()
    proc.wait_closed = AsyncMock()
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        assert await lsp_server.start() is True
    await asyncio.sleep(0.05)
    await lsp_server.stop()


@pytest.mark.asyncio
async def test_read_loop_survives_bad_messages_then_times_out(lsp_server):
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    with patch("asyncio.create_subprocess_exec") as mock_exec:
        mock_exec.return_value = _queued_subprocess(queue)
        assert await lsp_server.start() is True

    queue.put_nowait(
        _frame(
            {
                "jsonrpc": "2.0",
                "method": "window/logMessage",
                "params": {"message": "hi"},
            }
        )
    )
    queue.put_nowait(b"Content-Length: 8\r\n\r\nnot json")
    queue.put_nowait(_frame({"id": [], "result": 1}))

    lsp_server.config.timeout = 0.2
    with pytest.raises(LSPTimeoutError):
        await lsp_server.goto_definition("/never/here.py", 0, 0)
    await lsp_server.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_frame",
    [
        b"Content-Length: abc\r\n\r\n{}",
        b"Content-Length: -4\r\n\r\n{}",
        b"Content-Length: 999999999\r\n\r\n{}",
        b"X-No-Length: 1\r\n\r\n{}",
        b"X" * (20 * 1024),
    ],
    ids=["non-numeric", "negative", "oversized", "missing", "endless-header"],
)
async def test_read_loop_framing_error_fails_pending_requests_and_marks_dead(
    lsp_server, bad_frame
):
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    with patch("asyncio.create_subprocess_exec") as mock_exec:
        mock_exec.return_value = _queued_subprocess(queue)
        assert await lsp_server.start() is True

    async def inject_bad_frame():
        while 2 not in lsp_server.pending_requests:
            await asyncio.sleep(0.005)
        queue.put_nowait(bad_frame)

    feeder = asyncio.create_task(inject_bad_frame())
    lsp_server.config.timeout = 5
    with pytest.raises(LSPError) as exc_info:
        await lsp_server.goto_definition("/never/here.py", 0, 0)
    assert not isinstance(exc_info.value, LSPTimeoutError)
    await feeder
    assert lsp_server.initialized is False
    assert lsp_server.is_alive is False
    assert lsp_server.pending_requests == {}
    await lsp_server.stop()


@pytest.mark.asyncio
async def test_stop_closes_writer_even_when_drain_raises_broken_pipe(lsp_server):
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    proc = _queued_subprocess(queue)
    with patch("asyncio.create_subprocess_exec", return_value=proc):
        assert await lsp_server.start() is True

    proc.stdin.drain = AsyncMock(side_effect=BrokenPipeError("broken pipe"))
    await lsp_server.stop()
    proc.stdin.close.assert_called_once()
    assert lsp_server.process is None
    assert lsp_server.initialized is False


@pytest.mark.asyncio
async def test_diagnostics_cache_is_bounded(lsp_server, monkeypatch):
    from zrb.llm.capabilities.lsp.server import server as server_module

    monkeypatch.setattr(server_module, "_MAX_DIAGNOSTICS", 3)
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    with patch("asyncio.create_subprocess_exec") as mock_exec:
        mock_exec.return_value = _queued_subprocess(queue)
        assert await lsp_server.start() is True
    for i in range(5):
        queue.put_nowait(
            _frame(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/publishDiagnostics",
                    "params": {"uri": f"file:///f{i}.py", "diagnostics": []},
                }
            )
        )
    while "file:///f4.py" not in lsp_server.diagnostics:
        await asyncio.sleep(0.005)
    assert list(lsp_server.diagnostics) == [
        "file:///f2.py",
        "file:///f3.py",
        "file:///f4.py",
    ]
    await lsp_server.stop()


@pytest.mark.asyncio
async def test_error_response_raises_server_error(lsp_server):
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    with patch("asyncio.create_subprocess_exec") as mock_exec:
        mock_exec.return_value = _queued_subprocess(queue)
        assert await lsp_server.start() is True

    feeder = asyncio.create_task(
        _feed_when_pending(
            lsp_server,
            queue,
            {
                2: {
                    "error": {
                        "code": -32601,
                        "message": "Method Not Found",
                        "data": None,
                    }
                }
            },
        )
    )
    with pytest.raises(LSPServerError):
        await lsp_server.goto_definition("/never/here.py", 0, 0)
    await feeder


@pytest.mark.asyncio
async def test_a_request_from_the_server_is_not_the_answer_to_ours(lsp_server):
    """A server may send a request (it carries a method) whose id equals the id
    of one of ours in flight. It is not the response to ours and must not
    consume it, or the real response finds no one waiting."""
    queue = asyncio.Queue()
    queue.put_nowait(
        _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}})
    )
    with patch("asyncio.create_subprocess_exec") as mock_exec:
        mock_exec.return_value = _queued_subprocess(queue)
        assert await lsp_server.start() is True

    async def server_side():
        while 2 not in lsp_server.pending_requests:
            await asyncio.sleep(0.005)
        queue.put_nowait(
            _frame(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "window/workDoneProgress/create",
                    "params": {"token": "t"},
                }
            )
        )
        await asyncio.sleep(0.05)
        queue.put_nowait(
            _frame(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": [{"uri": "file:///a.py", "range": {}}],
                }
            )
        )

    feeder = asyncio.create_task(server_side())
    lsp_server.config.timeout = 2
    found = await lsp_server.goto_definition("/never/here.py", 0, 0)
    await feeder
    assert found == [{"uri": "file:///a.py", "range": {}}]


def _frame(payload):
    body = json.dumps(payload)
    return f"Content-Length: {len(body)}\r\n\r\n{body}".encode()


def _sent_requests(proc) -> list:
    "Every JSON-RPC message written to the server's stdin."
    messages = []
    for call in proc.stdin.write.call_args_list:
        raw = call.args[0]
        if isinstance(raw, bytes):
            raw = raw.decode()
        messages.append(json.loads(raw.partition("\r\n\r\n")[2]))
    return messages


def _queued_subprocess(queue):
    proc = MagicMock()
    proc.returncode = None
    proc.stdout = AsyncMock()

    async def mock_read(n=-1):
        return await queue.get()

    proc.stdout.read.side_effect = mock_read
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.wait = AsyncMock()
    proc.wait_closed = AsyncMock()
    return proc


async def _feed_when_pending(server, queue, responses):
    for request_id, payload in responses.items():
        while request_id not in server.pending_requests:
            await asyncio.sleep(0.005)
        queue.put_nowait(_frame({**payload, "id": request_id}))
