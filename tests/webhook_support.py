"""Controlled local receivers, a test CA and helpers for the A08 webhook tests.

Receivers listen only on loopback inside the test container. DNS answers come from a fake
resolver, so no test contacts a real external host or metadata service.
"""

import asyncio
import datetime
import json
import ssl
import time
from dataclasses import dataclass, field

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


@dataclass
class Received:
    method: str
    target: str
    headers: dict
    body: bytes
    at: float
    peer: str

    def json(self):
        return json.loads(self.body)


@dataclass
class Receiver:
    """Minimal HTTP/1.1 receiver that records raw request bytes and follows a scripted behavior.

    `behavior(request) -> (status, extra_header_lines, delay)`; a delay of None stalls forever.
    """

    host: str = "127.0.0.1"
    tls: ssl.SSLContext | None = None
    requests: list = field(default_factory=list)
    sni: list = field(default_factory=list)
    handshakes: int = 0

    def __post_init__(self):
        self.behavior = lambda request: (204, "", 0)
        self.handlers: set[asyncio.Task] = set()
        if self.tls is not None:
            self.tls.sni_callback = lambda _sock, name, _ctx: self.sni.append(name)

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.handle, self.host, 0, ssl=self.tls)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        self.server.close()
        for task in list(self.handlers):
            task.cancel()
        await asyncio.gather(*self.handlers, return_exceptions=True)

    async def handle(self, reader, writer):
        self.handlers.add(asyncio.current_task())
        self.handshakes += 1
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                if line:
                    name, value = line.split(":", 1)
                    headers[name.strip().lower()] = value.strip()
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            request = Received(method, target, headers, body, time.monotonic(), writer.get_extra_info("peername")[0])
            self.requests.append(request)
            status, extra, delay = self.behavior(request)
            if delay is None:
                await asyncio.sleep(3600)
            elif delay:
                await asyncio.sleep(delay)
            writer.write(f"HTTP/1.1 {status} Scripted\r\nContent-Length: 0\r\nConnection: close\r\n{extra}\r\n".encode())
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, TimeoutError, ssl.SSLError, ValueError):
            pass
        finally:
            self.handlers.discard(asyncio.current_task())
            writer.close()

    async def wait(self, count, timeout=15):
        async with asyncio.timeout(timeout):
            while len(self.requests) < count:
                await asyncio.sleep(0.02)
        return self.requests


class LocalCA:
    """An isolated certificate authority for local HTTPS receivers."""

    def __init__(self, directory):
        self.directory = directory
        self.key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Gatehouse Test CA")])
        now = datetime.datetime.now(datetime.UTC)
        self.cert = (
            x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(self.key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(self.key, hashes.SHA256())
        )
        self.ca_path = directory / "ca.pem"
        self.ca_path.write_bytes(self.cert.public_bytes(serialization.Encoding.PEM))

    def server_context(self, hostname):
        key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.datetime.now(datetime.UTC)
        cert = (
            x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)]))
            .issuer_name(self.cert.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
            .sign(self.key, hashes.SHA256())
        )
        cert_path, key_path = self.directory / f"{hostname}.pem", self.directory / f"{hostname}.key"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ))
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(cert_path, key_path)
        return context

    def client_context(self):
        return ssl.create_default_context(cafile=str(self.ca_path))
