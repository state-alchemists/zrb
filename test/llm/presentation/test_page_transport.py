"""Which page a session speaks through: the one registered, else the face server
the setting names, and never half of each.

The built-in transport's streams are assembled and tested beside the classes that
read them; what is under test here is the answer — which transport a caller is
handed, what `is_local` makes of it, and the one arrangement that is refused.
"""

import pytest

from zrb.config.config import CFG
from zrb.llm.presentation import face_server_transport, page_transport

REMOTE_URL = "http://127.0.0.1:7777"


class LocalTransport:
    """A project's own transport that says the voice is on this machine."""

    is_local = True

    def open_microphone(self, sample_rate, block_frames, callback):
        raise AssertionError("a transport's streams are not built by this test")

    def open_speaker(self, sample_rate, block_frames, read):
        raise AssertionError("a transport's streams are not built by this test")

    def open_typed(self):
        return None


class RemoteTransport(LocalTransport):
    is_local = False


def _set_url(monkeypatch, url):
    monkeypatch.setenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", url)


def _clear_url(monkeypatch):
    monkeypatch.delenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", raising=False)


def test_with_nothing_named_the_voice_is_this_machines(monkeypatch):
    _clear_url(monkeypatch)

    assert page_transport.get_page_transport() is None
    assert not page_transport.is_page_voice_selected()


def test_the_face_server_the_setting_names_is_the_default(monkeypatch):
    _set_url(monkeypatch, REMOTE_URL)

    transport = page_transport.get_page_transport()

    assert isinstance(transport, face_server_transport.FaceServerTransport)
    assert (
        page_transport.is_page_voice_selected()
    ), "a page's voice was taken for this one"


def test_the_default_is_one_transport_while_the_setting_stays_put(monkeypatch):
    """A caller compares transports to know whether the page moved: a new object
    every second would close and reopen the text box every second."""
    _set_url(monkeypatch, REMOTE_URL)

    assert page_transport.get_page_transport() is page_transport.get_page_transport()


def test_another_server_is_another_transport(monkeypatch):
    _set_url(monkeypatch, REMOTE_URL)
    first = page_transport.get_page_transport()
    _set_url(monkeypatch, "http://127.0.0.1:8888")

    assert page_transport.get_page_transport() is not first


def test_a_registered_transport_wins_over_the_setting(monkeypatch):
    """Explicit beats ambient: a page of your own is not overruled by a URL that
    happens to be set as well."""
    _set_url(monkeypatch, REMOTE_URL)
    mine = RemoteTransport()

    page_transport.use_page_transport(mine)

    assert page_transport.get_page_transport() is mine


def test_a_registered_transport_needs_no_server_named(monkeypatch):
    _clear_url(monkeypatch)
    mine = RemoteTransport()

    page_transport.use_page_transport(mine)

    assert page_transport.get_page_transport() is mine
    assert (
        page_transport.is_page_voice_selected()
    ), "a page's voice was taken for this one"


def test_registering_none_leaves_the_voice_to_the_setting(monkeypatch):
    _set_url(monkeypatch, REMOTE_URL)
    page_transport.use_page_transport(RemoteTransport())

    page_transport.use_page_transport(None)

    assert isinstance(
        page_transport.get_page_transport(), face_server_transport.FaceServerTransport
    )


def test_a_local_transport_beside_a_named_server_is_refused(monkeypatch):
    """Half of one arrangement and half of the other: the voice here, the camera
    and the text box on the page. Named rather than served that way."""
    _set_url(monkeypatch, REMOTE_URL)

    with pytest.raises(RuntimeError) as refusal:
        page_transport.use_page_transport(LocalTransport())

    assert "LLM_FACE_SERVER_URL" in str(refusal.value)


def test_a_local_transport_is_refused_when_the_server_arrives_later(monkeypatch):
    """`/set LLM_FACE_SERVER_URL ...` moves the voice mid-session, so a
    registration made with no server named must be refused once one arrives."""
    _clear_url(monkeypatch)
    page_transport.use_page_transport(LocalTransport())
    _set_url(monkeypatch, REMOTE_URL)

    with pytest.raises(RuntimeError):
        page_transport.get_page_transport()


def test_a_local_transport_stays_local_with_no_server_named(monkeypatch):
    _clear_url(monkeypatch)
    page_transport.use_page_transport(LocalTransport())

    assert page_transport.get_page_transport() is not None
    assert not page_transport.is_page_voice_selected()
