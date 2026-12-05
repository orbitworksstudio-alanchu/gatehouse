"""Opaque sessions and persistent, per-email login throttling."""

import hashlib
import re
import secrets
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime

from anyio import CapacityLimiter, to_thread
from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from fastapi import Request
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from gatehouse.api.admission import admitted
from gatehouse.api.errors import APIError
from gatehouse.db.transactions import require_transaction, transaction
from gatehouse.identity.models import LoginInput, RegisterInput, public_user
from gatehouse.ids import new_id

TOKEN_HEADER = re.compile(r"Bearer ([A-Za-z0-9_-]{43})", flags=re.IGNORECASE | re.ASCII)
FAILURE_LIMIT = 10
# Requests holding a password slot, and requests allowed to queue for one (bounded memory).
PASSWORD_ADMISSIONS = 32
PASSWORD_WAITING = 256


def _hash_password(password: bytes) -> str:
    return Argon2id(
        salt=secrets.token_bytes(16), length=32, iterations=3, lanes=1, memory_cost=32768,
    ).derive_phc_encoded(password)


def _verify_password(password: bytes, password_hash: str) -> bool:
    try:
        Argon2id.verify_phc_encoded(password, password_hash)
    except InvalidKey:
        return False
    return True


class PasswordWork:
    def __init__(self) -> None:
        self._workers = CapacityLimiter(2)
        self._admissions = CapacityLimiter(PASSWORD_ADMISSIONS)
        self.login_slots = CapacityLimiter(8)
        self.dummy_hash = ""

    async def initialize(self) -> None:
        self.dummy_hash = await self.hash(secrets.token_urlsafe(32))

    def admit(self) -> AbstractAsyncContextManager[None]:
        """Queue briefly for password work instead of rejecting ordinary bursts."""
        return admitted(self._admissions, max_waiting=PASSWORD_WAITING,
                        busy="Authentication is temporarily busy.")

    async def hash(self, password: str) -> str:
        return await to_thread.run_sync(_hash_password, password.encode("utf-8"), limiter=self._workers)

    async def verify(self, password: str, password_hash: str) -> bool:
        return await to_thread.run_sync(
            _verify_password, password.encode("utf-8"), password_hash, limiter=self._workers,
        )


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: str
    email: str
    name: str
    created_at: datetime
    token_hash: bytes

    def user(self) -> dict:
        return public_user(self.user_id, self.email, self.name, self.created_at)


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


def _unauthenticated() -> APIError:
    return APIError("unauthenticated", "A valid bearer token is required.")


async def authenticate(request: Request) -> Principal:
    values = request.headers.getlist("authorization")
    if len(values) != 1 or not (match := TOKEN_HEADER.fullmatch(values[0])):
        raise _unauthenticated()
    token_hash = _digest(match[1])
    async with request.app.state.pool.connection() as connection:
        result = await connection.execute("""
            SELECT u.id, u.email, u.name, u.created_at
            FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = %s AND s.expires_at > clock_timestamp()
        """, (token_hash,))
        row = await result.fetchone()
    if row is None:
        raise _unauthenticated()
    return Principal(*row, token_hash)


async def _new_session(connection: AsyncConnection, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    await connection.execute(
        "INSERT INTO sessions (token_hash, user_id) VALUES (%s, %s)", (_digest(token), user_id),
    )
    return token


async def revoke(pool: AsyncConnectionPool, principal: Principal) -> None:
    async with pool.connection() as connection:
        await connection.execute("DELETE FROM sessions WHERE token_hash = %s", (principal.token_hash,))


async def register(pool: AsyncConnectionPool, work: PasswordWork, payload: RegisterInput) -> dict:
    async with work.admit():
        password_hash = await work.hash(payload.password)
        async with transaction(pool) as connection:
            result = await connection.execute("""
                INSERT INTO users (id, email, name, password_hash) VALUES (%s, %s, %s, %s)
                ON CONFLICT (email) DO NOTHING RETURNING id, email, name, created_at
            """, (new_id(), payload.email, payload.name, password_hash))
            row = await result.fetchone()
            if row is None:
                raise APIError("email_taken", "An account already uses this email address.")
            token = await _new_session(connection, row[0])
    return {"user": public_user(*row), "token": token}


async def _record_failure(connection: AsyncConnection, email: str) -> None:
    await connection.execute("INSERT INTO login_failures (email) VALUES (%s)", (email,))
    # Reclaim expired rows across active and inactive emails in bounded batches.
    await connection.execute("""
        DELETE FROM login_failures
        WHERE id IN (
            SELECT id FROM login_failures
            WHERE failed_at <= statement_timestamp() - interval '60 seconds'
            ORDER BY failed_at, id LIMIT 32 FOR UPDATE SKIP LOCKED
        )
    """)


async def _recent_failures(connection: AsyncConnection, email: str) -> int:
    result = await connection.execute("""
        SELECT count(*) FROM login_failures
        WHERE email = %s AND failed_at > statement_timestamp() - interval '60 seconds'
    """, (email,))
    failures, = await result.fetchone()
    return failures


async def lock_login_email(connection: AsyncConnection, email: str) -> None:
    require_transaction(connection)
    digest = hashlib.blake2b(email.encode("ascii"), digest_size=8, person=b"gatehouse-login").digest()
    key = int.from_bytes(digest, "big", signed=True)
    await connection.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (key,))


async def _try_login(
    connection: AsyncConnection, work: PasswordWork, payload: LoginInput,
) -> tuple[dict | None, bool]:
    await lock_login_email(connection, payload.email)
    if await _recent_failures(connection, payload.email) > FAILURE_LIMIT:
        return None, True

    result = await connection.execute("""
        SELECT id, email, name, created_at, password_hash FROM users WHERE email = %s
    """, (payload.email,))
    user = await result.fetchone()
    valid = await work.verify(payload.password, user[-1] if user is not None else work.dummy_hash)
    if user is not None and valid:
        token = await _new_session(connection, user[0])
        return {"user": public_user(*user[:-1]), "token": token}, False

    await _record_failure(connection, payload.email)
    return None, await _recent_failures(connection, payload.email) > FAILURE_LIMIT


async def login(pool: AsyncConnectionPool, work: PasswordWork, payload: LoginInput) -> dict:
    async with work.admit(), work.login_slots:
        async with transaction(pool) as connection:
            session, limited = await _try_login(connection, work, payload)
    # Throw only after the transaction commits, including the threshold-crossing failure.
    if limited:
        raise APIError("rate_limited", "Too many failed logins. Try again later.")
    if session is None:
        raise APIError("unauthenticated", "Invalid email or password.")
    return session
