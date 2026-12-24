"""SSRF URL guard, DNS validation, IP-pinned HTTP transport, and browser request guards."""

import io
import ipaddress
import socket
import time
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.web.runtime import (
    LOCAL_PROCESSING_TIMEOUT_SECONDS,
    run_blocking,
)

# A fetch is a network read: only these schemes ever reach a fetcher.
_WEB_FETCH_SCHEMES = frozenset({"http", "https"})

# A longer chain is a loop or a redirect farm, not a page worth loading.
_MAX_WEB_REDIRECTS = 5

# One cap on every fetched body (plain HTTP, PDF, browser page) so a single huge
# download cannot exhaust memory or hold the worker thread.
MAX_WEB_RESPONSE_BYTES = 10 * 1024 * 1024
_STREAM_CHUNK_BYTES = 64 * 1024


class UnsafeWebUrlError(ValueError):
    """WebFetch refused a URL: a non-http scheme or a non-public host."""


def refuse_unsafe_web_url(url: str) -> None:
    """Raise `UnsafeWebUrlError` unless `url` is a public http(s) URL.

    The sandbox gate judges path-like arguments, not `url`, and `WebFetch` is
    NETWORK-tagged and plan-mode-allowed, so this is the only place the address
    is inspected. A `file://` URL would hand the model a local file the
    deny-read list keeps out of the file tools' reach; a loopback, private,
    link-local or cloud-metadata host turns the fetch into an SSRF pivot.
    """
    hostname = _get_validated_hostname(url)
    if CFG.LLM_WEB_ALLOW_PRIVATE_HOSTS:
        return
    _resolve_public_addresses(hostname)


def resolve_validated_addresses(
    url: str,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Every public address a connection to *url* may use, validated together.

    Returning the whole list lets the fetch fall back to the next address when
    the first cannot be reached (a dual-stack host with no IPv6 route); any
    non-public answer still refuses the name. The caller pins each socket to
    one of these addresses, so no second lookup can move it after validation.
    """
    return _resolve_public_addresses(_get_validated_hostname(url))


def is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True when `address` is a globally routable public address.

    `is_global` also rejects ranges such as RFC 6598 shared address space
    (100.64.0.0/10) that `is_private` omits. Multicast is excluded explicitly
    because `is_global` counts it, and it is never a fetchable destination.
    """
    return address.is_global and not address.is_multicast


async def resolve_proxy_addresses(host: str, port: int) -> list[str]:
    """Addresses the loopback proxy may connect to for *host*.

    The browser does not resolve the name; this is the one lookup, and the
    proxy connects to exactly these addresses. Re-validating here closes the
    DNS-rebinding window between the URL guard and the proxy connection. Under
    the private-host opt-in, private answers are accepted as returned.

    Public because it is the proxy's seam: the resolver a `PinnedProxy` is
    constructed with, and therefore the one place a test can drive a lookup
    without launching a browser (ADR-0035).
    """
    lookup = (
        _get_host_addresses
        if CFG.LLM_WEB_ALLOW_PRIVATE_HOSTS
        else _resolve_public_addresses
    )
    addresses = await run_blocking(
        lookup, host, timeout=LOCAL_PROCESSING_TIMEOUT_SECONDS
    )
    return [str(address) for address in addresses]


async def install_request_guard(target) -> None:
    """Abort every request *target* makes whose URL the web guard refuses.

    *target* is a `Page` or a `BrowserContext`: both expose `route`. Routing
    every request through the same guard covers main-frame redirects, iframes,
    subresources, and popup tabs. Every request is re-checked without caching
    so DNS rebinding cannot reuse an earlier verdict.
    """

    async def guard(route) -> None:
        try:
            await run_blocking(
                refuse_unsafe_web_url,
                route.request.url,
                timeout=LOCAL_PROCESSING_TIMEOUT_SECONDS,
            )
        except (OSError, ValueError):
            # A refusal is `UnsafeWebUrlError` (ValueError); a resolver failure
            # or blocking timeout is an OSError. Cancellation propagates.
            await route.abort()
            return
        await route.continue_()

    await target.route("**/*", guard)


def get_pinned_web_page_response(url: str, user_agent: str) -> requests.Response:
    """GET `url`, pinning every hop's connection to its validated address.

    The hostname is resolved once per hop and the socket connects to exactly
    that address, so an answer that changes after validation cannot redirect
    the request into a private network. Redirects are followed by hand on one
    session (so cookies survive) and each hop is validated and pinned again.
    """
    current_url = url
    redirects = 0
    deadline = time.monotonic() + CFG.LLM_WEB_HTTP_TIMEOUT / 1000
    session = requests.Session()
    try:
        while True:
            addresses = resolve_validated_addresses(current_url)
            response = _get_pinned_response(session, current_url, user_agent, addresses)
            if not response.is_redirect:
                _read_bounded_body(response, deadline)
                return response
            redirects += 1
            next_url = _get_next_redirect_url(current_url, response, redirects)
            response.close()
            current_url = next_url
    finally:
        session.close()


def get_web_page_response(url: str, user_agent: str) -> requests.Response:
    """GET `url`, re-validating every redirect hop against the URL guard.

    This is the fallback used when private hosts are opted in (and by the PDF
    shortcut there). The default public-only path uses
    `get_pinned_web_page_response`, which also pins the connection address.

    Each redirect hop is followed manually and validated so a public URL cannot
    bounce onto a refused host. `raise_for_status` stays with callers that also
    inspect headers.
    """
    refuse_unsafe_web_url(url)
    deadline = time.monotonic() + CFG.LLM_WEB_HTTP_TIMEOUT / 1000
    with requests.Session() as session:
        current_url = url
        redirects = 0
        while True:
            response = session.get(
                current_url,
                headers={"User-Agent": user_agent},
                timeout=CFG.LLM_WEB_HTTP_TIMEOUT / 1000,
                allow_redirects=False,
                stream=True,
            )
            if not response.is_redirect:
                _read_bounded_body(response, deadline)
                return response
            redirects += 1
            next_url = _get_next_redirect_url(current_url, response, redirects)
            response.close()
            current_url = next_url
            refuse_unsafe_web_url(current_url)


def refuse_oversized_web_body(declared_size: int | str | None) -> None:
    """Raise `ValueError` when a declared body size exceeds the shared cap."""
    try:
        size = int(declared_size)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return
    if size > MAX_WEB_RESPONSE_BYTES:
        raise ValueError(
            f"Response body exceeds the {MAX_WEB_RESPONSE_BYTES} byte limit "
            f"({size} bytes)."
        )


def _get_pinned_response(
    session: requests.Session,
    url: str,
    user_agent: str,
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address],
) -> requests.Response:
    """GET one hop on *session*, trying each validated *address* until one connects.

    Handles dual-stack hosts whose first address family is unreachable without
    ever trying an unvalidated address.
    """
    last_error: Exception | None = None
    for address in addresses:
        adapter = _PinnedAddressAdapter(str(address))
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        try:
            return session.get(
                url,
                # Set Host explicitly so urllib3 does not send the pinned IP as
                # the virtual host.
                headers={"User-Agent": user_agent, "Host": _get_host_header(url)},
                timeout=CFG.LLM_WEB_HTTP_TIMEOUT / 1000,
                allow_redirects=False,
                stream=True,
            )
        except requests.exceptions.ConnectionError as e:
            last_error = e
    if last_error is not None:
        raise last_error
    raise UnsafeWebUrlError(
        f"Refusing to open {url}: it has no validated address to connect to."
    )


class _PinnedAddressAdapter(HTTPAdapter):
    """Connect to one validated address, keeping the URL's host identity.

    Gives urllib3 a pool bound to the validated IP instead of letting requests
    perform a second DNS lookup. For HTTPS, `server_hostname` and
    `assert_hostname` preserve SNI and certificate verification on the URL's
    hostname; `_get_pinned_response` sets the `Host` header. Proxies are not
    used because the address pin is the point.
    """

    def __init__(self, address: str) -> None:
        self._address = address
        super().__init__()

    @property
    def address(self) -> str:
        """The address this adapter pins every connection to."""
        return self._address

    def get_connection_with_tls_context(
        self, request, verify: bool | str | None, proxies=None, cert=None
    ):
        parsed_url = urlsplit(str(request.url))
        scheme = parsed_url.scheme.lower()
        port = parsed_url.port or (443 if scheme == "https" else 80)
        # Keep requests' normal TLS pool settings (`cert_reqs`, CA bundle,
        # client certificate) so pinning never weakens certificate verification.
        _, tls_pool_kwargs = self.build_connection_pool_key_attributes(
            request, True if verify is None else verify, cert
        )
        pool_kwargs = dict(tls_pool_kwargs)
        if scheme == "https" and parsed_url.hostname:
            hostname = _encode_ascii_host(parsed_url.hostname)
            pool_kwargs["server_hostname"] = hostname
            pool_kwargs["assert_hostname"] = hostname
        return self.poolmanager.connection_from_host(
            host=self._address,
            port=port,
            scheme=scheme,
            pool_kwargs=pool_kwargs,
        )


def _read_bounded_body(response: requests.Response, deadline: float) -> None:
    """Read a streamed *response* body into memory within the byte cap and *deadline*.

    The body is left on `response.raw`, so callers read `response.content` as
    before. The cap counts decoded bytes, which also stops a small compressed
    bomb. The connection closes whether the read finishes or fails.
    """
    try:
        refuse_oversized_web_body(response.headers.get("Content-Length"))
        body = bytearray()
        for chunk in response.raw.stream(_STREAM_CHUNK_BYTES, decode_content=True):
            if time.monotonic() > deadline:
                raise requests.exceptions.Timeout(
                    "Timed out reading the response body within "
                    f"{CFG.ENV_PREFIX}_LLM_WEB_HTTP_TIMEOUT."
                )
            body.extend(chunk)
            refuse_oversized_web_body(len(body))
    finally:
        response.close()
    response.raw = io.BytesIO(bytes(body))


def _get_next_redirect_url(
    current_url: str, response: requests.Response, redirects: int
) -> str:
    """Resolve the next redirect hop, raising if the chain exceeds the limit."""
    if redirects > _MAX_WEB_REDIRECTS:
        raise requests.TooManyRedirects(
            f"Refusing to follow more than {_MAX_WEB_REDIRECTS} redirects.",
            response=response,
        )
    return urljoin(current_url, response.headers["Location"])


def _get_validated_hostname(url: str) -> str:
    """Return the hostname of an http(s) *url*, or refuse anything else."""
    parsed_url = urlsplit(url)
    scheme = parsed_url.scheme.lower()
    if scheme not in _WEB_FETCH_SCHEMES:
        raise UnsafeWebUrlError(
            f"Refusing to open a {scheme or 'scheme-less'} URL: WebFetch fetches "
            "http and https URLs only. [SYSTEM SUGGESTION]: Use an http(s) URL, "
            "or use WebSearch instead."
        )
    hostname = parsed_url.hostname
    if not hostname:
        raise UnsafeWebUrlError(
            "Refusing to open a URL with no hostname: WebFetch fetches http and "
            "https URLs only. [SYSTEM SUGGESTION]: Use an http(s) URL, or use "
            "WebSearch instead."
        )
    return hostname


def _resolve_public_addresses(
    hostname: str,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Return every address *hostname* resolves to, refusing any non-public one."""
    addresses = _get_host_addresses(hostname)
    for address in addresses:
        if is_public_address(address):
            continue
        raise UnsafeWebUrlError(
            f"Refusing to open {hostname}: it resolves to the non-public address "
            f"{address}. WebFetch reaches public hosts only; a local deployment "
            "that must fetch a private host can set "
            f"{CFG.ENV_PREFIX}_LLM_WEB_ALLOW_PRIVATE_HOSTS=on. "
            "[SYSTEM SUGGESTION]: Use a public URL, or use WebSearch instead."
        )
    return addresses


def _get_host_addresses(
    hostname: str,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Return every address `hostname` resolves to; an IP literal resolves to itself.

    Fails closed when a host does not resolve so the guard's answer stays total.
    """
    try:
        return [ipaddress.ip_address(hostname)]
    except ValueError:
        pass
    try:
        address_infos = socket.getaddrinfo(hostname, None)
    except OSError as e:
        raise UnsafeWebUrlError(
            f"Refusing to open {hostname}: it does not resolve "
            f"({type(e).__name__}). [SYSTEM SUGGESTION]: Check the URL's host, "
            "or use WebSearch instead."
        ) from None
    addresses = []
    for address_info in address_infos:
        # Strip IPv6 scope zone (e.g. `fe80::1%en0`) before parsing the address.
        try:
            addresses.append(
                ipaddress.ip_address(str(address_info[4][0]).split("%")[0])
            )
        except ValueError:
            continue
    if not addresses:
        raise UnsafeWebUrlError(
            f"Refusing to open {hostname}: it does not resolve to any address. "
            "[SYSTEM SUGGESTION]: Check the URL's host, or use WebSearch instead."
        )
    return addresses


def _encode_ascii_host(host: str) -> str:
    """Return *host* in ASCII wire form: IP literals unchanged, names IDNA-encoded.

    HTTP headers require latin-1 and TLS SNI requires the IDNA A-label.
    """
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host.encode("idna").decode("ascii")
    return host


def _get_host_header(url: str) -> str:
    """Return the `Host` header value for *url*, naming the hostname rather than the IP."""
    parsed_url = urlsplit(url)
    host = parsed_url.hostname or ""
    if ":" in host:  # IPv6 literals require brackets in a Host header.
        host = f"[{host}]"
    else:
        host = _encode_ascii_host(host)
    port = parsed_url.port
    default_port = 443 if parsed_url.scheme.lower() == "https" else 80
    if port is not None and port != default_port:
        host = f"{host}:{port}"
    return host
