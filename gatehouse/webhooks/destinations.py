"""Strict webhook URL parsing and destination address policy (SSRF defense).

Parsing is deliberately narrower than RFC 3986: anything ambiguous is rejected instead of being
normalized. Every resolved address must be public unless the exact hostname is allowlisted by
WEBHOOK_ALLOWED_HOSTS. Delivery connects to one of the validated addresses itself (see
`delivery.py`), so the HTTP client never performs an independent DNS lookup.
"""

import asyncio
import ipaddress
import re
import socket
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import BoundedSemaphore

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

MAX_URL_LENGTH = 2048
DNS_TIMEOUT_SECONDS = 2.0
DNS_WORKERS = 16
_dns_slots = BoundedSemaphore(DNS_WORKERS)
_dns_executor = ThreadPoolExecutor(max_workers=DNS_WORKERS, thread_name_prefix="gatehouse-dns")
NO_ADDRESS_ERRORS = frozenset({socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)})
DEFAULT_PORTS = {"http": 80, "https": 443}

URL_PATTERN = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<authority>[^/?#]*)(?P<path>/[^?#]*)?(?P<query>\?[^#]*)?"
)
HOST_PORT = re.compile(r"(?P<host>[A-Za-z0-9.-]+)(?::(?P<port>[1-9][0-9]{0,4}))?")
IPV6_PORT = re.compile(r"\[(?P<host>[0-9A-Fa-f:.]+)\](?::(?P<port>[1-9][0-9]{0,4}))?")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# A final label that is numeric or hexadecimal is an attempt at a numeric IPv4 form.
NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")
CANONICAL_OCTET = re.compile(r"0|[1-9][0-9]{0,2}")

# Well-known cloud metadata endpoints. All are already non-public; listed for explicit coverage.
METADATA_ADDRESSES = frozenset(ipaddress.ip_address(value) for value in (
    "169.254.169.254", "169.254.170.2", "169.254.169.253", "100.100.100.200", "192.0.0.192",
    "fd00:ec2::254",
))
# Prefixes that embed or translate to IPv4 destinations. They are rejected outright.
TRANSLATED_V6 = tuple(ipaddress.ip_network(value) for value in (
    "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32", "::/96",
))


class InvalidDestination(ValueError):
    """The URL is malformed, ambiguous or uses a forbidden destination."""


@dataclass(frozen=True, slots=True)
class Destination:
    scheme: str
    host: str  # Lowercase hostname or IP literal without brackets.
    port: int
    target: str  # Path and query sent in the request line.
    literal: IPAddress | None

    @property
    def host_header(self) -> str:
        host = f"[{self.host}]" if isinstance(self.literal, ipaddress.IPv6Address) else self.host
        return host if self.port == DEFAULT_PORTS[self.scheme] else f"{host}:{self.port}"


def parse_url(raw: object) -> Destination:
    if not isinstance(raw, str) or not 1 <= len(raw) <= MAX_URL_LENGTH:
        raise InvalidDestination("URL must be a string of 1 to 2048 characters.")
    # Printable ASCII only: no whitespace, control characters, backslashes or non-ASCII text.
    if any(not 0x21 <= ord(character) <= 0x7E for character in raw) or "\\" in raw:
        raise InvalidDestination("URL contains characters that are not allowed.")
    match = URL_PATTERN.fullmatch(raw)
    if match is None:
        raise InvalidDestination("URL must be an absolute http or https URL without a fragment.")
    scheme = match["scheme"].lower()
    if scheme not in DEFAULT_PORTS:
        raise InvalidDestination("Only http and https URLs are allowed.")
    authority = match["authority"]
    if "@" in authority or "%" in authority:
        raise InvalidDestination("URLs with credentials or encoded hosts are not allowed.")
    literal: IPAddress | None = None
    if authority.startswith("["):
        parts = IPV6_PORT.fullmatch(authority)
        if parts is None:
            raise InvalidDestination("Invalid IPv6 host.")
        try:
            literal = ipaddress.IPv6Address(parts["host"])
        except ValueError as error:
            raise InvalidDestination("Invalid IPv6 host.") from error
        host = literal.compressed
    else:
        parts = HOST_PORT.fullmatch(authority)
        if parts is None:
            raise InvalidDestination("Invalid host.")
        host = parts["host"].lower()
        literal = _hostname_or_ipv4(host)
    port = int(parts["port"]) if parts["port"] else DEFAULT_PORTS[scheme]
    if not 1 <= port <= 65535:
        raise InvalidDestination("Invalid port.")
    target = (match["path"] or "/") + (match["query"] or "")
    return Destination(scheme, host, port, target, literal)


def _hostname_or_ipv4(host: str) -> ipaddress.IPv4Address | None:
    if len(host) > 253 or host.endswith("."):
        raise InvalidDestination("Invalid host.")
    labels = host.split(".")
    if NUMERIC_LABEL.fullmatch(labels[-1]):
        # Only canonical dotted-decimal IPv4 is accepted: no integer, octal, hex or short forms.
        if len(labels) != 4 or not all(CANONICAL_OCTET.fullmatch(label) and int(label) <= 255 for label in labels):
            raise InvalidDestination("Only canonical dotted-decimal IPv4 addresses are allowed.")
        return ipaddress.IPv4Address(host)
    if not all(LABEL.fullmatch(label) for label in labels):
        raise InvalidDestination("Invalid host.")
    return None


def forbidden_address(address: IPAddress) -> bool:
    """True for loopback, private, link-local, metadata and every other non-public address."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return forbidden_address(address.ipv4_mapped)
        if any(address in network for network in TRANSLATED_V6):
            return True
        if address.is_site_local or address.scope_id is not None:
            return True
    return (
        address in METADATA_ADDRESSES or not address.is_global or address.is_private
        or address.is_loopback or address.is_link_local or address.is_multicast
        or address.is_reserved or address.is_unspecified
    )


def allowlisted(destination: Destination, allowed_hosts: Iterable[str]) -> bool:
    """Exact, case-insensitive hostname match. Not a suffix or wildcard match."""
    return destination.host in {host.lower() for host in allowed_hosts}


async def resolve(host: str, port: int) -> list[str]:
    """System DNS lookup. Tests replace this function to control answers."""
    slots = _dns_slots
    if not slots.acquire(blocking=False):
        raise ResolutionUnavailable
    try:
        work = _dns_executor.submit(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    except BaseException:
        slots.release()
        raise
    # Timing out the caller cannot stop an active libc lookup. Keep its slot until it exits.
    work.add_done_callback(lambda _: slots.release())
    result = asyncio.wrap_future(work)
    # A timed-out caller may never observe the eventual lookup exception.
    result.add_done_callback(asyncio.Future.exception)
    answers = await asyncio.shield(result)
    return [answer[4][0] for answer in answers]


class ResolutionFailed(Exception):
    pass


class ResolutionUnavailable(ResolutionFailed):
    """The resolver could not determine whether the host has an address."""


async def addresses_for(destination: Destination) -> list[IPAddress]:
    """Resolve once with a bounded wait. An IP literal is its own and only address."""
    if destination.literal is not None:
        return [destination.literal]
    try:
        async with asyncio.timeout(DNS_TIMEOUT_SECONDS):
            raw = await resolve(destination.host, destination.port)
    except socket.gaierror as error:
        if error.errno in NO_ADDRESS_ERRORS:
            raise ResolutionFailed from error
        raise ResolutionUnavailable from error
    except (OSError, TimeoutError, UnicodeError) as error:
        raise ResolutionUnavailable from error
    addresses: list[IPAddress] = []
    for value in raw:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            # Scoped (zone) or otherwise unparseable answers are never connectable destinations.
            raise InvalidDestination("The destination resolves to a forbidden address.") from None
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise ResolutionFailed
    return addresses


async def validated_addresses(destination: Destination, allowed_hosts: Iterable[str]) -> list[IPAddress]:
    """Resolve and require every answer to be public, unless the exact host is allowlisted.

    A mixed answer (any forbidden address) rejects the destination entirely.
    """
    addresses = await addresses_for(destination)
    if not allowlisted(destination, allowed_hosts) and any(forbidden_address(a) for a in addresses):
        raise InvalidDestination("The destination resolves to a forbidden address.")
    return addresses


async def check_registration(destination: Destination, allowed_hosts: Iterable[str]) -> None:
    """Reject a destination that resolves to a forbidden address.

    An unresolvable name is accepted: it resolves to nothing forbidden, and every delivery
    resolves and validates again before connecting.
    """
    try:
        await validated_addresses(destination, allowed_hosts)
    except ResolutionUnavailable:
        raise
    except ResolutionFailed:
        return
