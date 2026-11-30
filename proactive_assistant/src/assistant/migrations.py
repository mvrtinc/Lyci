"""Версионируемые expand-миграции, включаемые также в frozen backend."""
import hashlib

MIGRATIONS = (
    (1, """
        ALTER TABLE hitl_requests ADD COLUMN IF NOT EXISTS action_hash TEXT;
        ALTER TABLE hitl_requests ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
        UPDATE hitl_requests SET status = 'expired', resolved_at = clock_timestamp(),
            resolved_by = 'migration'
        WHERE status = 'pending' AND (action_hash IS NULL OR expires_at IS NULL);
    """),
)


async def apply_migrations(pool) -> None:
    async with pool.acquire() as connection:
        async with connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7391823001)")
            await connection.execute("""
                CREATE TABLE IF NOT EXISTS lyci_schema_migrations (
                    version INTEGER PRIMARY KEY, checksum TEXT NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            for version, sql in MIGRATIONS:
                checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
                previous = await connection.fetchval(
                    "SELECT checksum FROM lyci_schema_migrations WHERE version = $1", version,
                )
                if previous is not None:
                    if previous != checksum:
                        raise RuntimeError("Изменено содержимое применённой миграции")
                    continue
                await connection.execute(sql)
                await connection.execute(
                    "INSERT INTO lyci_schema_migrations (version, checksum) VALUES ($1, $2)",
                    version, checksum,
                )
