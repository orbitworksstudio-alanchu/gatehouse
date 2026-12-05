"""Bounded waiting for scarce in-process work (password hashing, CSV streaming)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from anyio import CapacityLimiter, fail_after

from gatehouse.api.errors import APIError

# Long enough for a full queue to drain at measured throughput (see DECISIONS D20),
# short enough to answer well before common 30 s client timeouts.
WAIT_SECONDS = 10.0


@asynccontextmanager
async def admitted(
    limiter: CapacityLimiter, *, max_waiting: int, busy: str, wait_seconds: float | None = None,
) -> AsyncIterator[None]:
    """Hold one slot of `limiter`, queueing at most `max_waiting` callers for `wait_seconds`.

    A queued caller holds no database connection. The slot is released on success,
    failure and cancellation.
    """
    if limiter.available_tokens < 1 and limiter.statistics().tasks_waiting >= max_waiting:
        raise APIError("service_unavailable", busy)
    try:
        with fail_after(WAIT_SECONDS if wait_seconds is None else wait_seconds):
            await limiter.acquire()
    except TimeoutError:
        raise APIError("service_unavailable", busy) from None
    try:
        yield
    finally:
        limiter.release()
