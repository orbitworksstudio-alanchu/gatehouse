"""FastAPI application and database-backed readiness endpoint."""

import asyncio
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass

from anyio import CapacityLimiter
from fastapi import APIRouter, FastAPI, Request
from psycopg.errors import UndefinedTable
from starlette.responses import JSONResponse

from gatehouse.api.errors import APIError, register_error_handlers
from gatehouse.api.pagination import CursorCodec
from gatehouse.api.serialization import json_response
from gatehouse.attendees.routes import router as attendees_router
from gatehouse.config import Settings
from gatehouse.db.migrate import migrate
from gatehouse.db.transactions import make_pool
from gatehouse.events.covers import router as covers_router
from gatehouse.events.routes import router as events_router
from gatehouse.finance.routes import router as finance_router
from gatehouse.identity.auth import PasswordWork
from gatehouse.identity.routes import router as identity_router
from gatehouse.orders.expiry import run_expiry
from gatehouse.orders.promo_routes import router as promos_router
from gatehouse.orders.routes import router as orders_router
from gatehouse.orders.tickets import router as tickets_router
from gatehouse.teams.routes import router as teams_router
from gatehouse.waitlist import service as waitlist
from gatehouse.waitlist.routes import router as waitlist_router
from gatehouse.webhooks.routes import router as webhooks_router
from gatehouse.webhooks.secrets import SecretBox
from gatehouse.webhooks.worker import WebhookWorker

router = APIRouter(prefix="/api")


@dataclass(frozen=True, slots=True)
class WebhookConfig:
    allowed_hosts: tuple[str, ...]
    box: SecretBox


def run_webhooks(worker: WebhookWorker) -> Awaitable[None]:
    return worker.run()


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    pool = request.app.state.pool
    migration = request.app.state.migration
    try:
        async with pool.connection(timeout=1) as connection:
            result = await connection.execute(
                "SELECT 1 FROM schema_migrations WHERE (version, name, checksum) = (%s, %s, %s)",
                migration.identity(),
            )
            if await result.fetchone() is None:
                raise APIError("service_unavailable", "Database schema is not ready.")
    except UndefinedTable as error:
        raise APIError("service_unavailable", "Database schema is not ready.") from error
    return json_response({"status": "ok"})


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config = settings if settings is not None else Settings.from_env()
        pool = make_pool(config)
        # Delivery uses its own two connections and never holds one during network I/O.
        webhook_pool = make_pool(config, name="gatehouse-webhooks", min_size=0, max_size=2)
        try:
            await pool.open(wait=True, timeout=35)
            await webhook_pool.open()
            app.state.migration = await migrate(pool)
            app.state.pool = pool
            app.state.settings = config
            waitlist.configure(config.order_hold_seconds)
            app.state.cursors = CursorCodec(config.cursor_key)
            app.state.cover_decoders = CapacityLimiter(2)
            app.state.attendee_exports = CapacityLimiter(2)
            passwords = PasswordWork()
            await passwords.initialize()
            app.state.passwords = passwords
            box = SecretBox(config.cursor_key)
            app.state.webhooks = WebhookConfig(config.webhook_allowed_hosts, box)
            expiry = asyncio.create_task(run_expiry(pool), name="order-expiry")
            webhooks = asyncio.create_task(run_webhooks(WebhookWorker(
                webhook_pool, box, retry_base=config.webhook_retry_base_seconds,
                allowed_hosts=config.webhook_allowed_hosts,
            )), name="webhook-delivery")
            try:
                yield
            finally:
                for task in (expiry, webhooks):
                    task.cancel()
                for task in (expiry, webhooks):
                    with suppress(asyncio.CancelledError):
                        await task
        finally:
            await webhook_pool.close()
            await pool.close()

    app = FastAPI(
        title="Gatehouse",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    register_error_handlers(app)
    app.include_router(router)
    app.include_router(identity_router)
    app.include_router(events_router)
    app.include_router(orders_router)
    app.include_router(promos_router)
    app.include_router(tickets_router)
    app.include_router(finance_router)
    app.include_router(waitlist_router)
    app.include_router(attendees_router)
    app.include_router(covers_router)
    app.include_router(teams_router)
    app.include_router(webhooks_router)
    return app


app = create_app()
