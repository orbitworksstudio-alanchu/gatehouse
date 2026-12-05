"""Pool configuration and the transaction boundary for Gatehouse writes."""

import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool

from gatehouse.config import Settings


def make_pool(
    settings: Settings, *, name: str = "gatehouse", min_size: int = 1, max_size: int = 12,
) -> AsyncConnectionPool:
    """The API pool, or a small separate pool so background delivery cannot starve requests."""
    return AsyncConnectionPool(
        kwargs={
            "host": settings.db_host,
            "dbname": settings.db_name,
            "user": settings.db_user,
            "password": settings.db_password,
            "autocommit": True,
            "connect_timeout": 3,
            "application_name": name,
            "options": "-c timezone=UTC -c statement_timeout=10000 -c idle_in_transaction_session_timeout=15000",
        },
        min_size=min_size,
        max_size=max_size,
        # Queued requests hold no connection. 128 covers 100 clients (88 waiting on 12) without
        # rejecting; the 2 s timeout still bounds each wait (A12.1, DECISIONS D20).
        max_waiting=128,
        timeout=2,
        check=AsyncConnectionPool.check_connection,
        open=False,
        name=name,
    )


@asynccontextmanager
async def transaction(pool: AsyncConnectionPool) -> AsyncIterator[AsyncConnection]:
    """Borrow one connection and commit or roll back the entire operation."""
    async with pool.connection() as connection:
        async with connection.transaction():
            yield connection


@asynccontextmanager
async def read_snapshot(pool: AsyncConnectionPool) -> AsyncIterator[AsyncConnection]:
    """Keep multi-query visibility checks on one committed view without taking write locks."""
    async with transaction(pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        yield connection


def require_transaction(connection: AsyncConnection) -> None:
    if connection.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("This operation requires an active database transaction.")


async def lock_event(connection: AsyncConnection, organization_id: str, event_id: str) -> None:
    """Serialize inventory writers for one tenant event until transaction end."""
    require_transaction(connection)
    event_key = json.dumps([organization_id, event_id], separators=(",", ":")).encode()
    digest = hashlib.blake2b(event_key, digest_size=8, person=b"gatehouse-event").digest()
    lock_key = int.from_bytes(digest, "big", signed=True)
    await connection.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (lock_key,))
