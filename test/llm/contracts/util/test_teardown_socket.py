"""`shut_down_socket`: ending a blocked read must not fail on a source that has
no socket left to end it on."""

import http.client
import socket

from zrb.llm.contracts.util.teardown import shut_down_socket


def test_a_response_already_closed_at_the_end_of_its_body_is_left_alone():
    """`HTTPResponse` drops its file once the body ends, and `fileno` then
    reaches for that file: `'NoneType' object has no attribute 'fileno'`."""
    ours, theirs = socket.socketpair()
    with ours, theirs:
        response = http.client.HTTPResponse(ours)
        response.close()

        shut_down_socket(response)  # does not raise


def test_a_source_with_no_descriptor_is_left_alone():
    class NoSocket:
        def fileno(self):
            raise ValueError("I/O operation on closed file")

    shut_down_socket(NoSocket())  # does not raise


def test_a_live_socket_is_shut_down_and_left_open():
    ours, theirs = socket.socketpair()
    with ours, theirs:
        reader = ours.makefile("rb")

        shut_down_socket(reader)

        assert reader.fileno() == ours.fileno()  # detached, never closed
        assert theirs.recv(1) == b""  # the peer sees the end
