"Direct tests for the hook pipe reader."

import os
import subprocess
import sys

import pytest

from zrb.llm.capabilities.hook.execution.process_io import (
    _MAX_HOOK_OUTPUT_BYTES,
    _read_pipe,
    has_exited,
    read_hook_output,
    wait_for_exit,
)


def _drain_fake_pipe(pipe: "_FakePipe | None") -> bytes:
    "Read a `_FakePipe` to EOF and close it — the `communicate()` stand-in's"
    if pipe is None:
        return b""
    chunks = []
    while True:
        try:
            data = os.read(pipe.fileno(), 65536)
        except OSError:
            break
        if not data:
            break
        chunks.append(data)
    pipe.close()
    return b"".join(chunks)


class _FakePipe:
    "A read/write end of a real OS pipe, with an optionally failing close()."

    def __init__(self, fd, close_error=None):
        self._fd = fd
        self._close_error = close_error
        self.close_calls = 0

    def fileno(self):
        return self._fd

    def close(self):
        self.close_calls += 1
        if self._close_error is not None:
            raise self._close_error
        try:
            os.close(self._fd)
        except OSError:
            pass


class _FakeProc:
    "An already-exited process whose streams are real pipes."

    def __init__(self, stdout=b"", stderr=b"", stdin=False, close_error=None):
        self.stdout = self._readable(stdout)
        self.stderr = self._readable(stderr, close_error=close_error)
        self.stdin = None
        if stdin:

            self.stdin_r, stdin_w = os.pipe()
            self.stdin = _FakePipe(stdin_w)
        self.returncode = 0

    @staticmethod
    def _readable(data, close_error=None):
        read_fd, write_fd = os.pipe()
        if data:
            os.write(write_fd, data)
        os.close(write_fd)
        return _FakePipe(read_fd, close_error=close_error)

    def poll(self):
        return self.returncode

    def wait(self):
        return self.returncode

    def communicate(self, input=None):

        if input and self.stdin is not None:
            os.write(self.stdin.fileno(), input)
        if self.stdin is not None:
            self.stdin.close()
        out = _drain_fake_pipe(self.stdout)
        err = _drain_fake_pipe(self.stderr)
        self.wait()
        return out, err


def test_read_hook_output_collects_both_streams_to_eof():
    "Whatever the child wrote before exiting is returned in full."
    process = _FakeProc(stdout=b"out-payload", stderr=b"err-payload")

    stdout, stderr = read_hook_output(process, b"")

    assert stdout == b"out-payload"
    assert stderr == b"err-payload"


def test_read_hook_output_closes_stdin_when_there_is_nothing_to_send():
    "An empty payload closes stdin immediately rather than registering it."
    process = _FakeProc(stdout=b"ok", stdin=True)

    stdout, _ = read_hook_output(process, b"")

    assert stdout == b"ok"
    assert process.stdin.close_calls >= 1


def test_read_hook_output_delivers_the_stdin_payload():
    "A non-empty payload is written to the child before the reader finishes."
    process = _FakeProc(stdout=b"ok", stdin=True)

    stdout, _ = read_hook_output(process, b'{"hook_event_name": "Notification"}')

    assert stdout == b"ok"

    assert b"Notification" in os.read(process.stdin_r, 4096)


class _ProcThatExitsAfterTheFirstPoll:
    "A child that finishes and flushes between the first select and the poll."

    def __init__(self):
        stdout_r, self._stdout_w = os.pipe()
        stderr_r, self._stderr_w = os.pipe()
        self.stdin_r, stdin_w = os.pipe()
        self.stdout = _FakePipe(stdout_r)
        self.stderr = _FakePipe(stderr_r)
        self.stdin = _FakePipe(stdin_w)
        self.returncode = 0
        self._exited = False

    def poll(self):
        if not self._exited:
            self._exited = True
            os.write(self._stdout_w, b"hello-context")
            os.close(self._stdout_w)
            os.close(self._stderr_w)
        return self.returncode

    def wait(self):
        return self.returncode

    def communicate(self, input=None):

        if input and self.stdin is not None:
            os.write(self.stdin.fileno(), input)
        if self.stdin is not None:
            self.stdin.close()
        self.poll()
        out = _drain_fake_pipe(self.stdout)
        err = _drain_fake_pipe(self.stderr)
        self.wait()
        return out, err


def test_read_hook_output_does_not_drop_a_child_that_exits_in_the_first_poll():
    "A child exiting during the first poll must not lose its output."
    process = _ProcThatExitsAfterTheFirstPoll()

    stdout, _ = read_hook_output(process, b'{"hook_event_name": "SessionStart"}')

    assert stdout == b"hello-context"


class _ProcThatWritesAsItExits:
    """A child that writes and exits just after a select found nothing to read.

    Its stdout stays open, as when a backgrounded descendant holds the pipe, so
    no EOF arrives: the output is only ever seen by reading what is buffered.
    """

    def __init__(self):
        stdout_r, self.stdout_w = os.pipe()
        stderr_r, self.stderr_w = os.pipe()
        self.stdout = _FakePipe(stdout_r)
        self.stderr = _FakePipe(stderr_r)
        self.stdin = None
        self.returncode = 0
        self._has_written = False

    def poll(self):
        if not self._has_written:
            self._has_written = True
            os.write(self.stdout_w, b"late-context")
        return self.returncode

    def wait(self):
        return self.returncode


@pytest.mark.skipif(os.name != "posix", reason="polls POSIX pipes")
def test_read_hook_output_keeps_output_written_as_the_child_exits():
    "Output buffered when the child exits is read, even with no EOF to wait for."
    process = _ProcThatWritesAsItExits()
    try:
        stdout, _ = read_hook_output(process, b"")
    finally:
        os.close(process.stdout_w)
        os.close(process.stderr_w)

    assert stdout == b"late-context"


@pytest.mark.skipif(
    os.name != "posix",
    reason="the close-error guard is in the selector loop; Windows uses communicate",
)
def test_read_hook_output_survives_a_pipe_that_fails_to_close():
    "A close() that raises must not escape."
    process = _FakeProc(
        stdout=b"fine", stderr=b"", close_error=RuntimeError("close failed")
    )

    stdout, stderr = read_hook_output(process, b"")

    assert stdout == b"fine"
    assert stderr == b""
    assert process.stderr.close_calls >= 1


@pytest.mark.skipif(
    not hasattr(os, "waitid"), reason="needs waitid to see an exit without reaping"
)
def test_an_exited_child_is_seen_but_left_unreaped():
    """Unreaped, its pid, and with it the hook's process group id, cannot be
    reused before a timed-out hook's group is signalled again."""
    process = subprocess.Popen([sys.executable, "-c", ""])

    wait_for_exit(process)

    assert has_exited(process)
    assert process.returncode is None  # nobody reaped it
    assert process.wait() == 0
    assert has_exited(process)  # and once reaped, it still reads as exited


@pytest.mark.skipif(os.name != "posix", reason="polls POSIX pipes")
def test_read_hook_output_caps_what_it_retains_but_drains_to_eof():
    "A noisy child neither grows memory without bound nor blocks on a full pipe."
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'x' * 3_000_000); "
            "sys.stderr.buffer.write(b'e' * 3_000_000)",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    stdout, stderr = read_hook_output(process, b"")
    process.wait()

    assert len(stdout) == _MAX_HOOK_OUTPUT_BYTES
    assert len(stderr) == _MAX_HOOK_OUTPUT_BYTES
    assert process.returncode == 0


@pytest.mark.skipif(os.name != "posix", reason="polls POSIX pipes")
def test_read_pipe_discards_bytes_past_the_cap():
    import selectors

    read_fd, write_fd = os.pipe()
    os.write(write_fd, b"abcdefgh")
    sel = selectors.DefaultSelector()
    pipe = os.fdopen(read_fd, "rb", buffering=0)
    key = sel.register(pipe, selectors.EVENT_READ)
    buf = bytearray()
    try:
        _read_pipe(sel, key, buf, max_bytes=5)
        os.write(write_fd, b"ij")
        _read_pipe(sel, key, buf, max_bytes=5)
    finally:
        sel.close()
        pipe.close()
        os.close(write_fd)

    assert bytes(buf) == b"abcde"
