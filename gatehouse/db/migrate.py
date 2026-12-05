"""Apply an ordered, checksum-verified SQL migration prefix at startup."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from psycopg_pool import AsyncConnectionPool

from gatehouse.db.transactions import transaction

MIGRATIONS = Path(__file__).with_name("migrations")


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    checksum: str
    script: str

    def identity(self) -> tuple[int, str, str]:
        return self.version, self.name, self.checksum


def load_migrations(directory: Path) -> list[Migration]:
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        match = re.fullmatch(r"([0-9]{4})_[a-z0-9_]+\.sql", path.name)
        if match is None or int(match[1]) != len(migrations) + 1:
            raise RuntimeError(f"Invalid or out-of-sequence migration: {path.name}")
        data = path.read_bytes()
        migrations.append(Migration(int(match[1]), path.name, hashlib.sha256(data).hexdigest(), data.decode()))
    if not migrations:
        raise RuntimeError("No SQL migrations found.")
    return migrations


async def migrate(pool: AsyncConnectionPool, directory: Path = MIGRATIONS) -> Migration:
    migrations = load_migrations(directory)
    async with transaction(pool) as connection:
        # The two-integer advisory key space is separate from the event bigint keys.
        await connection.execute("SELECT pg_advisory_xact_lock(1195463749, 1)")
        await connection.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version integer PRIMARY KEY,
                name text NOT NULL UNIQUE,
                checksum text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
            )
        """)
        result = await connection.execute("SELECT version, name, checksum FROM schema_migrations ORDER BY version")
        applied = await result.fetchall()
        if applied != [migration.identity() for migration in migrations[: len(applied)]]:
            raise RuntimeError("Applied migrations differ from the packaged migration prefix.")
        for migration in migrations[len(applied) :]:
            await connection.execute(migration.script, prepare=False)
            await connection.execute(
                "INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                migration.identity(),
            )
    return migrations[-1]
