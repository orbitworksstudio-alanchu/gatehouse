"""One signed webhook HTTP attempt over a connection pinned to a validated address.

httpcore performs HTTP/1.1 framing and TLS. Its network backend is replaced by one that ignores
the hostname and connects to the address validated by `destinations`, so no second DNS lookup can
redirect the connection (DNS rebinding). TLS still verifies the certificate against the original
hostname, which is also sent as SNI and in the Host header. httpcore never reads proxy environment
variables and never follows redirects.
"""

import asyncio
import functools
import hashlib
import hmac
import ssl
import time
from dataclasses import dataclass

import certifi
import httpcore

from gatehouse.webhooks import destinations
from gatehouse.webhooks.destinations import Destination, InvalidDestination, ResolutionFailed

ATTEMPT_TIMEOUT_SECONDS = 5.0
USER_AGENT = "Gatehouse-Webhooks/1"


@functools.cache
def _verified_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def default_ssl_context() -> ssl.SSLContext:
    """Certificate and hostname verification stay on. Tests replace this to trust a local CA.

    The context is built once: loading the CA bundle on every attempt would block the event loop.
    """
    return _verified_context()


def signature(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return "sha256=" + digest


@dataclass(frozen=True, slots=True)
class AttemptResult:
    status_code: int | None
    error: str | None

    @property
    def succeeded(self) -> bool:
        return self.error is None


class PinnedBackend(httpcore.AsyncNetworkBackend):
    """Connects every request to one already-validated IP address."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        return await self.inner.connect_tcp(
            self.address, port, timeout=timeout, local_address=local_address, socket_options=socket_options,
        )

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError("Unix sockets are not webhook destinations.")

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


def classify(status: int) -> AttemptResult:
    if 200 <= status <= 299:
        return AttemptResult(status, None)
    return AttemptResult(status, "redirect" if 300 <= status <= 399 else "http_status")


async def attempt(url: str, secret: str, body: bytes, allowed_hosts: tuple[str, ...]) -> AttemptResult:
    """Validate, connect, send and read only the status line and headers, all within five seconds."""
    try:
        async with asyncio.timeout(ATTEMPT_TIMEOUT_SECONDS):
            return await _attempt(url, secret, body, allowed_hosts)
    except TimeoutError:
        return AttemptResult(None, "timeout")


async def _attempt(url: str, secret: str, body: bytes, allowed_hosts: tuple[str, ...]) -> AttemptResult:
    try:
        destination = destinations.parse_url(url)
        addresses = await destinations.validated_addresses(destination, allowed_hosts)
    except InvalidDestination:
        return AttemptResult(None, "forbidden_destination")
    except ResolutionFailed:
        return AttemptResult(None, "dns_error")
    return await send(destination, str(addresses[0]), secret, body)


async def send(destination: Destination, address: str, secret: str, body: bytes) -> AttemptResult:
    timestamp = str(int(time.time()))
    headers = [
        (b"Host", destination.host_header.encode()),
        (b"User-Agent", USER_AGENT.encode()),
        (b"Content-Type", b"application/json"),
        (b"Content-Length", str(len(body)).encode()),
        (b"X-Gatehouse-Timestamp", timestamp.encode()),
        (b"X-Gatehouse-Signature", signature(secret, timestamp, body).encode()),
        (b"Connection", b"close"),
    ]
    url = httpcore.URL(
        scheme=destination.scheme.encode(), host=destination.host.encode(),
        port=destination.port, target=destination.target.encode(),
    )
    timeouts = {"connect": ATTEMPT_TIMEOUT_SECONDS, "read": ATTEMPT_TIMEOUT_SECONDS,
                "write": ATTEMPT_TIMEOUT_SECONDS, "pool": ATTEMPT_TIMEOUT_SECONDS}
    try:
        async with httpcore.AsyncConnectionPool(
            ssl_context=default_ssl_context() if destination.scheme == "https" else None,
            max_connections=1, http1=True, http2=False, retries=0,
            network_backend=PinnedBackend(address),
        ) as pool:
            # The body is never read: closing the stream discards it, bounding memory use.
            async with pool.stream("POST", url, headers=headers, content=body,
                                   extensions={"timeout": timeouts}) as response:
                return classify(response.status)
    except (httpcore.ConnectTimeout, httpcore.ReadTimeout, httpcore.WriteTimeout, httpcore.PoolTimeout):
        return AttemptResult(None, "timeout")
    except httpcore.ConnectError as error:
        cause = error.__cause__ or error.__context__
        return AttemptResult(None, "tls_error" if isinstance(cause, ssl.SSLError) else "connection_error")
    except (httpcore.RemoteProtocolError, httpcore.LocalProtocolError, httpcore.ProtocolError):
        return AttemptResult(None, "protocol_error")
    except (httpcore.NetworkError, OSError):
        return AttemptResult(None, "connection_error")
    except ssl.SSLError:
        return AttemptResult(None, "tls_error")
