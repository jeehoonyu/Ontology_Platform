"""Where the server's own outbound HTTP calls may connect (review finding 4).

Webhook deliveries, model gateway providers, embedding providers and bring-your-own model
endpoints all POST to an address a project member configured. Each checks the URL first
(scheme, credentials, host allow-list); this module adds the two network rules they share:

* `address_allowed`: unless private networks are allowed, an address must be globally
  routable (`ipaddress.is_global`) and not multicast. That refuses loopback, RFC 1918,
  link-local (cloud metadata), shared address space 100.64.0.0/10 (carrier-grade NAT, some
  cloud internals), benchmarking, documentation and reserved ranges, by what the standard
  library knows rather than by a list kept here. An IPv4-mapped (::ffff:a.b.c.d) or NAT64
  (64:ff9b::a.b.c.d) IPv6 address is judged by the IPv4 address it carries.
* Pinning: `opener()` returns a urllib opener whose connections resolve the host once, check
  every address, and connect to a checked address, so a name cannot answer a public address
  to the check and a private one to the connection (DNS rebinding between check and
  connect). TLS still verifies the certificate against the host name, and the Host header is
  unchanged.

Known limit: when a forward proxy carries the request (HTTP(S)_PROXY, not bypassed by
NO_PROXY), the proxy resolves the name and connects; this server checks the name's addresses
before the request but cannot pin the proxy's connection. Restrict the proxy's own egress
where that matters.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple, Type

_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class OutboundRefused(ValueError, RuntimeError):
    """The destination is not one this server may connect to.

    Both a ValueError (what the webhook code catches) and a RuntimeError (what the model
    gateway's callers catch), so each reports it as its own refusal."""


def address_allowed(address: str, allow_private: bool) -> bool:
    try:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return False
    if allow_private:
        return True
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return bool(ip.is_global) and not ip.is_multicast


def checked_addresses(host: str, port: int, allow_private: bool, refusal: str) -> List[str]:
    """Every address `host` resolves to, if all are allowed; else OutboundRefused(refusal)."""
    host = (host or "").strip("[]")
    try:
        literal = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None:
        addresses = [host]
    else:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise OutboundRefused("host could not be resolved") from exc
        addresses = []
        for info in infos:
            if info[4][0] not in addresses:
                addresses.append(info[4][0])
    if not addresses or not all(address_allowed(a, allow_private) for a in addresses):
        raise OutboundRefused(refusal)
    return addresses


def _pinned_create_connection(target_host: Optional[str], allow_private: bool, refusal: str):
    target = (target_host or "").strip("[]").lower()

    def create(address: Tuple[str, int], timeout: Any = socket._GLOBAL_DEFAULT_TIMEOUT,  # type: ignore[attr-defined]
               source_address: Any = None, *args: Any, **kwargs: Any) -> socket.socket:
        host, port = address[0], address[1]
        if str(host).strip("[]").lower() != target:
            # A proxy: it resolves the destination itself (see the module's known limit).
            sock = socket.create_connection(address, timeout, source_address)
        else:
            last: Optional[OSError] = None
            sock = None
            for ip in checked_addresses(host, port, allow_private, refusal):
                try:
                    sock = socket.create_connection((ip, port), timeout, source_address)
                    break
                except OSError as exc:
                    last = exc
            if sock is None:
                raise last or OSError("no address could be connected")
        return sock

    return create


def _pinned_class(base: Type[http.client.HTTPConnection], req: urllib.request.Request, allow_private: bool,
                  refusal: str, on_socket: Optional[Callable[[socket.socket], None]]):
    target = urllib.parse.urlsplit(req.full_url).hostname

    def build(host: str, **kwargs: Any) -> http.client.HTTPConnection:
        connection = base(host, **kwargs)
        connection._create_connection = _pinned_create_connection(target, allow_private, refusal)  # type: ignore[attr-defined]
        if on_socket is not None:
            connect = connection.connect

            def connect_and_report() -> None:
                # Reported once connected (the TLS socket, for https): urllib drops the
                # connection's own reference after the headers, the answer keeps reading it.
                connect()
                if connection.sock is not None:
                    on_socket(connection.sock)

            connection.connect = connect_and_report  # type: ignore[method-assign]
        return connection

    return build


class PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, allow_private: bool, refusal: str, on_socket: Optional[Callable[[socket.socket], None]] = None):
        super().__init__()
        self._guard = (allow_private, refusal, on_socket)

    def http_open(self, req):
        return self.do_open(_pinned_class(http.client.HTTPConnection, req, *self._guard), req)


class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, allow_private: bool, refusal: str, on_socket: Optional[Callable[[socket.socket], None]] = None):
        super().__init__()
        self._guard = (allow_private, refusal, on_socket)

    def https_open(self, req):
        return self.do_open(_pinned_class(http.client.HTTPSConnection, req, *self._guard), req, context=self._context)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx is the answer, not an instruction: urllib raises it as an HTTPError."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def opener(allow_private: bool, refusal: str, *handlers: Any,
           on_socket: Optional[Callable[[socket.socket], None]] = None) -> urllib.request.OpenerDirector:
    """A urllib opener whose direct connections go only to checked addresses."""
    return urllib.request.build_opener(*handlers, PinnedHTTPHandler(allow_private, refusal, on_socket),
                                       PinnedHTTPSHandler(allow_private, refusal, on_socket))


class BoundedResponse(NamedTuple):
    status_code: int
    content: bytes
    truncated: bool


def post_bounded(url: str, body: bytes, headers: Dict[str, str], *, deadline_seconds: float, max_bytes: int,
                 allow_private: bool, refusal: str) -> BoundedResponse:
    """One POST, redirects not followed, finished or abandoned within `deadline_seconds` in all.

    A per-operation socket timeout alone lets a receiver that trickles its answer hold the
    request far past it; here a timer closes the connection at the deadline, whatever phase it
    is in, and the answer is read up to `max_bytes` (the rest is not read). Raises
    OutboundRefused for a refused address, TimeoutError at the deadline, OSError for transport
    failures; an HTTP error status is returned, not raised.
    """
    sockets: List[socket.socket] = []
    expired = threading.Event()

    def kill() -> None:
        expired.set()
        for sock in list(sockets):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    started = time.monotonic()
    timer = threading.Timer(max(0.05, deadline_seconds), kill)
    timer.daemon = True
    timer.start()
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        try:
            response = opener(allow_private, refusal, NoRedirect(), on_socket=sockets.append).open(
                request, timeout=max(0.05, deadline_seconds))
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            status = int(getattr(response, "status", None) or response.getcode())
            chunks: List[bytes] = []
            size = 0
            truncated = False
            while True:
                if time.monotonic() - started > deadline_seconds:
                    raise TimeoutError("the receiver did not answer within the deadline")
                # read1: what has arrived (up to the size), not "wait until all of it has".
                reader = getattr(response, "read1", None) or response.read
                chunk = reader(min(65536, max_bytes + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > max_bytes:
                    truncated = True
                    break
        if expired.is_set():
            # The timer cut the connection: what was read is not the whole answer.
            raise TimeoutError("the receiver did not answer within the deadline")
        content = b"".join(chunks)[:max_bytes]
        return BoundedResponse(status, content, truncated)
    except (OSError, http.client.HTTPException) as exc:
        if isinstance(exc, OutboundRefused):
            raise
        if expired.is_set() or isinstance(exc, TimeoutError):
            raise TimeoutError("the receiver did not answer within the deadline") from exc
        if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, OutboundRefused):
            raise exc.reason from exc
        raise OSError(str(getattr(exc, "reason", exc))) from exc
    finally:
        timer.cancel()
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass
