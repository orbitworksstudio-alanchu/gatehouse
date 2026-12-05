import asyncio
import os

import httpx
import pytest
from psycopg.errors import CheckViolation, DivisionByZero

from gatehouse.config import Settings
from gatehouse.db.migrate import MIGRATIONS, migrate
from gatehouse.db.outbox import enqueue
from gatehouse.db.transactions import lock_event, make_pool, transaction
from gatehouse.ids import new_id
from gatehouse.main import create_app

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(os.environ.get("GATEHOUSE_DB_TESTS") != "1", reason="Use the Compose test service."),
]


async def fetch_one(pool, statement, parameters=()):
    async with pool.connection() as connection:
        result = await connection.execute(statement, parameters)
        return await result.fetchone()


@pytest.mark.anyio
async def test_actual_health():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/health")
            assert response.status_code == 200
            assert response.content == b'{"status":"ok"}'


def test_migrations_are_repeatable_checksum_bound_and_atomic(tmp_path):
    async def check():
        async with make_pool(Settings.from_env()) as pool:
            await migrate(pool)
            statement = "SELECT version, name, checksum, applied_at FROM schema_migrations ORDER BY version"
            async with pool.connection() as connection:
                original = await (await connection.execute(statement)).fetchall()
            first, second = await asyncio.gather(migrate(pool), migrate(pool))
            assert first == second
            assert original[-1][:3] == first.identity()
            async with pool.connection() as connection:
                assert await (await connection.execute(statement)).fetchall() == original

            for path in MIGRATIONS.glob("*.sql"):
                (tmp_path / path.name).write_bytes(path.read_bytes())

            migration_file = tmp_path / first.name
            migration_file.write_bytes((MIGRATIONS / first.name).read_bytes() + b"\n")
            with pytest.raises(RuntimeError, match="packaged migration prefix"):
                await migrate(pool, tmp_path)

            migration_file.write_bytes((MIGRATIONS / first.name).read_bytes())
            (tmp_path / f"{first.version + 1:04d}_test_failure.sql").write_text(
                "CREATE TABLE a01_failed_migration_probe (id integer);\nSELECT 1 / 0;"
            )
            with pytest.raises(DivisionByZero):
                await migrate(pool, tmp_path)
            assert await fetch_one(pool, "SELECT to_regclass('a01_failed_migration_probe')") == (None,)
            assert await fetch_one(pool, "SELECT count(*) FROM schema_migrations") == (len(original),)

    asyncio.run(check())


def test_failed_multi_row_write_rolls_back_and_success_commits():
    async def check():
        tenant = new_id()

        async with make_pool(Settings.from_env()) as pool:
            async with pool.connection() as connection:
                with pytest.raises(RuntimeError, match="active database transaction"):
                    await enqueue(connection, organization_id=tenant, topic="test", payload={})

            with pytest.raises(CheckViolation):
                async with transaction(pool) as connection:
                    await enqueue(connection, organization_id=tenant, topic="test.first", payload={})
                    await enqueue(connection, organization_id=tenant, topic="", payload={})

            query = "SELECT id, payload FROM outbox WHERE organization_id = %s"
            assert await fetch_one(pool, query, (tenant,)) is None

            try:
                async with transaction(pool) as connection:
                    message = await enqueue(connection, organization_id=tenant, topic="test.ok", payload={"n": 1})
                assert await fetch_one(pool, query, (tenant,)) == (message, {"n": 1})
            finally:
                async with transaction(pool) as connection:
                    await connection.execute("DELETE FROM outbox WHERE organization_id = %s", (tenant,))

    asyncio.run(check())


def test_event_lock_serializes_same_event_and_releases_at_rollback():
    class Abort(Exception):
        pass

    async def check():
        tenant, event = new_id(), new_id()
        attempt = asyncio.Event()
        entered = asyncio.Event()
        waiter_pid = None

        async with make_pool(Settings.from_env()) as pool:
            async def second_writer():
                nonlocal waiter_pid
                async with transaction(pool) as connection:
                    waiter_pid = connection.info.backend_pid
                    attempt.set()
                    await lock_event(connection, tenant, event)
                    entered.set()

            async with asyncio.TaskGroup() as tasks:
                with pytest.raises(Abort):
                    async with transaction(pool) as connection:
                        await lock_event(connection, tenant, event)
                        tasks.create_task(second_writer())
                        await asyncio.wait_for(attempt.wait(), timeout=3)
                        async with asyncio.timeout(3):
                            while True:
                                row = await fetch_one(
                                    pool,
                                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = %s AND locktype = 'advisory' AND NOT granted)",
                                    (waiter_pid,),
                                )
                                if row == (True,):
                                    break
                                await asyncio.sleep(0.01)
                        assert not entered.is_set()
                        async with transaction(pool) as independent:
                            await asyncio.wait_for(lock_event(independent, tenant, new_id()), timeout=2)
                        raise Abort
                await asyncio.wait_for(entered.wait(), timeout=3)

    asyncio.run(check())


def test_runtime_database_role_is_not_a_superuser_or_public_schema_owner():
    async def check():
        async with make_pool(Settings.from_env()) as pool:
            assert await fetch_one(pool, """
                SELECT rolsuper, rolcreatedb, rolcreaterole,
                       has_schema_privilege(current_user, 'public', 'CREATE'),
                       current_setting('search_path')
                FROM pg_roles WHERE rolname = current_user
            """) == (False, False, False, False, "gatehouse")

    asyncio.run(check())
