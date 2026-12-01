"""The built-in page: the face server's microphone, speaker and text box, built
where a caller asks for them.

The routes themselves are tested beside the classes that read them; what is
under test here is the assembly — that the transport hands those classes the
rate, the block, the sink and the token a caller gave it, and that it never
claims the voice is on this machine.
"""

import pytest

from zrb.config.config import CFG
from zrb.llm.presentation import face_server_transport
from zrb.llm.presentation.face_server_transport import FaceServerTransport

pytest.importorskip("numpy")

REMOTE_URL = "http://127.0.0.1:7777"


class FakeMicrophone:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs


class FakeOutputStream:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class FakeTyped:
    def __init__(self, url, headers):
        self.url, self.headers = url, headers


def _token(monkeypatch, value):
    monkeypatch.setenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_TOKEN", value)


def test_the_pages_voice_is_never_this_machines():
    assert FaceServerTransport(REMOTE_URL).is_local is False


def test_the_microphone_is_the_pages_at_the_rate_and_block_it_was_given(monkeypatch):
    monkeypatch.setattr(face_server_transport, "RemoteMicrophone", FakeMicrophone)
    callback = lambda *args: None  # noqa: E731

    microphone = FaceServerTransport(REMOTE_URL).open_microphone(
        sample_rate=16000, block_frames=480, callback=callback
    )

    assert microphone.args[1] is callback, "the blocks reach nobody else's callback"
    assert microphone.kwargs["samplerate"] == 16000
    assert microphone.kwargs["blocksize"] == 480
    assert microphone.kwargs["url"] == REMOTE_URL
    assert (
        microphone.kwargs["timeout"]
        == face_server_transport.MICROPHONE_READ_TIMEOUT_SECONDS
    )


def test_the_speaker_is_the_pages_at_the_rate_and_block_it_was_given(monkeypatch):
    monkeypatch.setattr(face_server_transport, "RemoteOutputStream", FakeOutputStream)
    read = lambda frames: b""  # noqa: E731

    speaker = FaceServerTransport(REMOTE_URL).open_speaker(
        sample_rate=24000, block_frames=512, read=read
    )

    assert speaker.kwargs["read"] is read, "the sentence would be read by someone else"
    assert speaker.kwargs["sample_rate"] == 24000
    assert speaker.kwargs["block_frames"] == 512
    assert speaker.kwargs["url"] == REMOTE_URL
    assert speaker.kwargs["timeout"] == face_server_transport.SPEAKER_TIMEOUT_SECONDS


def test_the_text_box_is_the_pages_route(monkeypatch):
    monkeypatch.setattr(face_server_transport, "RemoteTyped", FakeTyped)

    reader = FaceServerTransport(REMOTE_URL).open_typed()

    assert reader.url == REMOTE_URL


def test_the_servers_token_travels_with_every_route(monkeypatch):
    """One token names both sides of the pair, and every route that reaches the
    page carries it."""
    _token(monkeypatch, "shared")
    monkeypatch.setattr(face_server_transport, "RemoteOutputStream", FakeOutputStream)
    monkeypatch.setattr(face_server_transport, "RemoteTyped", FakeTyped)
    transport = FaceServerTransport(REMOTE_URL)
    expected = {"Authorization": "Bearer shared"}

    speaker = transport.open_speaker(sample_rate=16000, block_frames=480, read=bytes)

    assert speaker.kwargs["headers"] == expected
    assert transport.open_typed().headers == expected
