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
    (2, """
        CREATE TABLE IF NOT EXISTS action_runs (
            action_id TEXT PRIMARY KEY, correlation_id TEXT NOT NULL, request_id TEXT,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            action_type TEXT NOT NULL, action_hash TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('proposed','awaiting_approval','approved','running','completed','failed','rejected','expired','unknown')),
            is_proactive BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        CREATE INDEX IF NOT EXISTS action_runs_correlation ON action_runs(user_id,correlation_id);
        CREATE TABLE IF NOT EXISTS action_events (
            id BIGSERIAL PRIMARY KEY,
            action_id TEXT NOT NULL REFERENCES action_runs(action_id),
            correlation_id TEXT NOT NULL, user_id BIGINT NOT NULL,
            kind TEXT NOT NULL, approval_id BIGINT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        CREATE INDEX IF NOT EXISTS action_events_action ON action_events(action_id,id);
        ALTER TABLE hitl_requests ADD COLUMN IF NOT EXISTS action_id TEXT;
        ALTER TABLE hitl_requests ADD COLUMN IF NOT EXISTS correlation_id TEXT;
        ALTER TABLE hitl_requests ADD COLUMN IF NOT EXISTS request_id TEXT;
        ALTER TABLE hitl_requests ADD COLUMN IF NOT EXISTS is_proactive BOOLEAN NOT NULL DEFAULT FALSE;
        ALTER TABLE IF EXISTS actions_log ADD COLUMN IF NOT EXISTS action_id TEXT;
        ALTER TABLE IF EXISTS actions_log ADD COLUMN IF NOT EXISTS correlation_id TEXT;
        ALTER TABLE IF EXISTS actions_log ADD COLUMN IF NOT EXISTS request_id TEXT;
        UPDATE hitl_requests SET status='expired', resolved_at=clock_timestamp(),resolved_by='migration'
        WHERE status='pending' AND (action_id IS NULL OR correlation_id IS NULL);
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
