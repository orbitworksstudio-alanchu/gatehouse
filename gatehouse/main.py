"""FastAPI application and database-backed readiness endpoint."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from psycopg.errors import UndefinedTable
from starlette.responses import JSONResponse

from gatehouse.api.errors import APIError, register_error_handlers
from gatehouse.api.pagination import CursorCodec
from gatehouse.api.serialization import json_response
from gatehouse.config import Settings
from gatehouse.db.migrate import migrate
from gatehouse.db.transactions import make_pool
from gatehouse.events.routes import router as events_router
from gatehouse.identity.auth import PasswordWork
from gatehouse.identity.routes import router as identity_router

router = APIRouter(prefix="/api")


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
        try:
            await pool.open(wait=True, timeout=35)
            app.state.migration = await migrate(pool)
            app.state.pool = pool
            app.state.settings = config
            app.state.cursors = CursorCodec(config.cursor_key)
            passwords = PasswordWork()
            await passwords.initialize()
            app.state.passwords = passwords
            yield
        finally:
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
    return app


app = create_app()
