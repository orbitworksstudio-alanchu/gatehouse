"""PostgreSQL-backed delivery worker with leases, bounded concurrency and exponential retries.

Each attempt has three phases, and no database connection is held during network activity:

1. Claim (short transaction): lock due rows with SKIP LOCKED, count the attempt, record it as
   `in_progress` and lease the delivery. Counting before sending bounds the number of HTTP
   requests at five even if a process dies mid-attempt.
2. Send: DNS validation and the HTTP request, outside any transaction, bounded at five seconds.
3. Finish (short transaction): record the response and either complete the delivery or schedule
   the next attempt. The lease token prevents a stale worker from overwriting newer state.

A crash between phases leaves an expired lease. The next claim marks that attempt `interrupted`
and retries if attempts remain, so restarts recover without operator action.
"""

import asyncio
import logging
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from psycopg_pool import AsyncConnectionPool

from gatehouse.db.transactions import transaction
from gatehouse.ids import new_id
from gatehouse.webhooks import delivery
from gatehouse.webhooks.secrets import SecretBox

MAX_ATTEMPTS = 5
LEASE_SECONDS = 30
CONCURRENCY = 16
POLL_SECONDS = 0.2
log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Claim:
    delivery_id: int
    attempt_id: str
    attempt: int
    lease_token: str
    url: str
    secret: str
    body: bytes


def backoff_seconds(base: float, attempt: int) -> float:
    """Delay after failed attempt n: WEBHOOK_RETRY_BASE_SECONDS × 2^(n−1)."""
    return base * 2 ** (attempt - 1)


async def claim_due(pool: AsyncConnectionPool, box: SecretBox, base: float, limit: int) -> list[Claim]:
    claims = []
    async with transaction(pool) as connection:
        result = await connection.execute("""
            WITH due AS (
                SELECT id FROM webhook_deliveries
                WHERE status = 'pending' AND next_attempt_at <= clock_timestamp()
                  AND (lease_until IS NULL OR lease_until <= clock_timestamp())
                ORDER BY next_attempt_at, id LIMIT %s FOR UPDATE SKIP LOCKED
            )
            SELECT d.id, d.attempts, d.lease_token, d.body, s.id, s.url, s.secret_ciphertext, s.deleted_at
            FROM due JOIN webhook_deliveries d USING (id) JOIN webhook_subscriptions s ON s.id = d.subscription_id
            ORDER BY d.next_attempt_at, d.id
        """, (limit,))
        for delivery_id, attempts, stale_lease, body, subscription_id, url, ciphertext, deleted_at in await result.fetchall():
            if stale_lease is not None:
                # The previous attempt's worker stopped before recording a result.
                await connection.execute("""
                    UPDATE webhook_attempts SET outcome = 'failed', error = 'interrupted', completed_at = clock_timestamp()
                    WHERE delivery_id = %s AND attempt = %s AND outcome = 'in_progress'
                """, (delivery_id, attempts))
            if deleted_at is not None or attempts >= MAX_ATTEMPTS:
                await connection.execute("""
                    UPDATE webhook_deliveries SET status = %s, lease_token = NULL, lease_until = NULL,
                        completed_at = clock_timestamp()
                    WHERE id = %s
                """, ("cancelled" if deleted_at is not None else "failed", delivery_id))
                continue
            try:
                secret = box.decrypt(subscription_id, ciphertext)
            except (InvalidTag, ValueError):
                # Unusable key material must not block the queue head on every pass.
                log.warning("Webhook secret could not be decrypted; delivery marked failed")
                await connection.execute("""
                    UPDATE webhook_deliveries SET status = 'failed', lease_token = NULL, lease_until = NULL,
                        completed_at = clock_timestamp()
                    WHERE id = %s
                """, (delivery_id,))
                continue
            attempt, token, attempt_id = attempts + 1, new_id(), new_id()
            # If this attempt is interrupted, recovery waits for the lease and the normal backoff.
            await connection.execute("""
                UPDATE webhook_deliveries SET attempts = %(attempt)s, lease_token = %(token)s,
                    lease_until = clock_timestamp() + make_interval(secs => %(lease)s),
                    next_attempt_at = clock_timestamp() + make_interval(secs => %(delay)s)
                WHERE id = %(id)s
            """, {"attempt": attempt, "token": token, "lease": LEASE_SECONDS,
                  "delay": backoff_seconds(base, attempt), "id": delivery_id})
            await connection.execute("""
                INSERT INTO webhook_attempts (id, delivery_id, subscription_id, attempt) VALUES (%s, %s, %s, %s)
            """, (attempt_id, delivery_id, subscription_id, attempt))
            claims.append(Claim(delivery_id, attempt_id, attempt, token, url, secret, body.encode("utf-8")))
    return claims


async def finish(pool: AsyncConnectionPool, claim: Claim, result: delivery.AttemptResult, base: float) -> None:
    async with transaction(pool) as connection:
        # Recovery acquires the delivery before its attempt. Use the same order here.
        await connection.execute("SELECT id FROM webhook_deliveries WHERE id = %s FOR UPDATE", (claim.delivery_id,))
        await connection.execute("""
            UPDATE webhook_attempts SET status_code = %s, outcome = %s, error = %s, completed_at = clock_timestamp()
            WHERE id = %s AND outcome = 'in_progress'
        """, (result.status_code, "succeeded" if result.succeeded else "failed", result.error, claim.attempt_id))
        if result.succeeded or claim.attempt >= MAX_ATTEMPTS:
            await connection.execute("""
                UPDATE webhook_deliveries SET status = %s, lease_token = NULL, lease_until = NULL,
                    completed_at = clock_timestamp()
                WHERE id = %s AND lease_token = %s AND status = 'pending'
            """, ("succeeded" if result.succeeded else "failed", claim.delivery_id, claim.lease_token))
        else:
            await connection.execute("""
                UPDATE webhook_deliveries SET lease_token = NULL, lease_until = NULL,
                    next_attempt_at = clock_timestamp() + make_interval(secs => %s)
                WHERE id = %s AND lease_token = %s AND status = 'pending'
            """, (backoff_seconds(base, claim.attempt), claim.delivery_id, claim.lease_token))


class WebhookWorker:
    def __init__(self, pool: AsyncConnectionPool, box: SecretBox, *, retry_base: float,
                 allowed_hosts: tuple[str, ...]) -> None:
        self.pool = pool
        self.box = box
        self.retry_base = retry_base
        self.allowed_hosts = allowed_hosts
        self.running: set[asyncio.Task] = set()

    async def deliver(self, claim: Claim) -> None:
        result = await delivery.attempt(claim.url, claim.secret, claim.body, self.allowed_hosts)
        await finish(self.pool, claim, result, self.retry_base)

    async def poll_once(self) -> int:
        capacity = CONCURRENCY - len(self.running)
        if capacity <= 0:
            return 0
        claims = await claim_due(self.pool, self.box, self.retry_base, capacity)
        for claim in claims:
            task = asyncio.create_task(self._guarded(claim), name="webhook-delivery")
            self.running.add(task)
            task.add_done_callback(self.running.discard)
        return len(claims)

    async def _guarded(self, claim: Claim) -> None:
        try:
            await self.deliver(claim)
        except Exception as error:
            # The lease expires and recovery records the attempt as interrupted. Never log URLs.
            log.warning("Webhook attempt could not be recorded (%s)", type(error).__name__)

    async def run(self) -> None:
        try:
            while True:
                try:
                    await self.poll_once()
                except Exception as error:
                    log.warning("Webhook claim pass failed (%s)", type(error).__name__)
                await asyncio.sleep(POLL_SECONDS)
        finally:
            for task in list(self.running):
                task.cancel()
            await asyncio.gather(*self.running, return_exceptions=True)
