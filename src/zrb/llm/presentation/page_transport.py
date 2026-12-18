"""Which page carries this session's voice and text box.

With no transport registered and no face server named, both are this machine's:
the microphone and the speaker are the audio device's, and there is no text box
at all, because a text box belongs to a page. `get_page_transport` answers
``None`` then, and every caller opens what it always opened.

There are two ways to name a page. `LLM_FACE_SERVER_URL` names the server zrb
ships with (`zrb.llm.presentation.face_server_transport`); `use_page_transport`
registers one of your own, for a page whose routes or payload are not the
built-in's — a websocket, an HTTP page with a route of its own. A registered
transport wins over the setting, because explicit beats ambient. A transport
that says `is_local` while the setting names a server is refused rather than
half-remote: the voice would be here while the page still held the camera and
the text box, which is neither arrangement.

The setting is read on every call rather than once: `/set LLM_FACE_SERVER_URL
...` moves the voice without a restart, and the answer has to move with it. The
built-in transport is kept while the server it names stays put, so a caller that
compares transports to know whether the page moved does not see a new one every
second.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.util.face_server import get_remote_url

if TYPE_CHECKING:
    from zrb.llm.presentation.any_page_transport import AnyPageTransport

# The transport a project registered, or None while the setting decides.
_registered: "AnyPageTransport | None" = None
# The built-in transport, and the URL it was built for.
_built_in: "AnyPageTransport | None" = None
_built_in_url: "str | None" = None


def use_page_transport(transport: "AnyPageTransport | None") -> None:
    """Register *transport* as where this process's page comes from.

    ``None`` clears a registration, leaving the voice to `LLM_FACE_SERVER_URL`
    and this machine. A transport that says `is_local` while that setting names
    a face server is refused here, and again where the transport is read, since
    the setting can be moved after the registration.
    """
    global _registered
    if transport is not None:
        _refuse_half_remote(transport)
    _registered = transport


def get_page_transport() -> "AnyPageTransport | None":
    """The page this session speaks and hears through, or ``None`` for the
    devices of this machine.

    A registered transport answers first, whatever the setting says. Otherwise
    the setting does: the face server it names, or ``None`` where it names
    nothing.
    """
    global _built_in, _built_in_url
    if _registered is not None:
        _refuse_half_remote(_registered)
        return _registered
    url = get_remote_url()
    if url is None:
        _built_in, _built_in_url = None, None
        return None
    if _built_in is None or _built_in_url != url:
        _built_in, _built_in_url = _create_face_server_transport(url), url
    return _built_in


def is_page_voice_selected() -> bool:
    """Whether the voice this session speaks and hears belongs to a page rather
    than to this machine's audio devices.

    This is the question the player asks before it opens anything: an answer of
    ``True`` means no local device and no player program, because either would
    say the sentence in a second room.
    """
    transport = get_page_transport()
    return transport is not None and not transport.is_local


def _create_face_server_transport(url: str) -> "AnyPageTransport":
    """The built-in transport for *url*, imported where it is built.

    The module that builds the three stream classes imports the microphone, the
    speaker and the text box — and those packages are the ones that ask this
    module where the voice is. Imported at module level, the two would be
    half-built at once, whichever came first; imported here, this module is
    whole before anything it asks for is read.
    """
    # lazy: circular — page_transport -> face_server_transport -> dictation/speech/typed -> page_transport
    from zrb.llm.presentation.face_server_transport import FaceServerTransport

    return FaceServerTransport(url)


def _refuse_half_remote(transport: "AnyPageTransport") -> None:
    """Refuse a transport that keeps the voice here while a page is named.

    *transport* says `is_local`, so every sentence plays on this machine, while
    `LLM_FACE_SERVER_URL` still names a page for the camera and the text box.
    Half of one arrangement and half of the other leaves a user unable to say
    from either setting where their voice is, so it is named instead.
    """
    url = get_remote_url()
    if not transport.is_local or url is None:
        return
    raise RuntimeError(
        f"A page transport that says is_local is registered while "
        f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL names {url}: the voice would "
        "come from this machine, and the page would still carry the camera "
        "and the text box. Clear that setting to keep the voice here, or "
        "register a transport whose is_local is False."
    )
