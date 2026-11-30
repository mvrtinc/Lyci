"""Реальный PostgreSQL, только временная изолированная тестовая схема."""
import asyncio
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio

from assistant.approvals import ActionSnapshot, PostgresApprovalManager
from assistant.config import AppConfig
from assistant.migrations import apply_migrations
from assistant import migrations
from assistant.ooda.orchestrator import OODAOrchestrator, Observation


@pytest_asyncio.fixture
async def approval_pool():
    dsn = os.environ.get("LYCI_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Для PostgreSQL integration нужен LYCI_TEST_DATABASE_URL")
    schema = "lyci_approval_test_" + uuid.uuid4().hex
    admin = await asyncpg.connect(dsn)
    pool = None
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=12,
                                        server_settings={"search_path": schema})
        source = (Path(__file__).resolve().parents[1] / "db/schema.sql").read_text(encoding="utf-8")
        hitl_sql = source[source.index("CREATE TABLE IF NOT EXISTS hitl_requests"):]
        # Эмулируем реальную схему 2.0 до expand-миграции.
        hitl_sql = hitl_sql.replace("    action_hash     TEXT,\n", "").replace("    expires_at      TIMESTAMPTZ,\n", "")
        await pool.execute("CREATE TABLE users (id BIGINT PRIMARY KEY); INSERT INTO users VALUES (1), (2)")
        await pool.execute(hitl_sql)
        await pool.execute("INSERT INTO hitl_requests (user_id, action_type) VALUES (1, 'legacy')")
        await apply_migrations(pool)
        yield pool
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()


@pytest.mark.asyncio
async def test_migration_is_repeatable_and_expires_legacy_requests(approval_pool):
    await asyncio.gather(apply_migrations(approval_pool), apply_migrations(approval_pool))
    assert await approval_pool.fetchval("SELECT count(*) FROM lyci_schema_migrations") == 1
    assert await approval_pool.fetchval("SELECT status FROM hitl_requests WHERE action_type='legacy'") == "expired"


@pytest.mark.asyncio
async def test_concurrent_resolves_execute_tool_once(approval_pool):
    calls = []

    async def run(**kwargs):
        calls.append(kwargs)
        await asyncio.sleep(0)
        return {"ok": True}

    engine = OODAOrchestrator(AppConfig(), None, None, approval_pool,
                              documents=None, facts=None, episodes=None, goals=None,
                              tools=SimpleNamespace(run=run), notify=None)
    params = {"target": "один.txt", "value": 1.0}
    request_id = await engine._enqueue_hitl(Observation(1, "создай файл"), "write", params, "test")
    params["target"] = "другой.txt"
    answers = await asyncio.gather(*(engine.resolve_hitl(request_id, 1, True) for _ in range(12)))
    assert sum(answer["ok"] for answer in answers) == 1
    assert len(calls) == 1
    assert calls[0]["params"] == {"target": "один.txt", "value": 1}
    assert await approval_pool.fetchval("SELECT status FROM hitl_requests WHERE id=$1", request_id) == "approved"


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["expiry", "params", "action_type", "null_params"])
async def test_expired_or_changed_action_is_not_authorized(approval_pool, mutation):
    manager = PostgresApprovalManager(approval_pool)
    request_id = await manager.create(1, ActionSnapshot.capture("write", {"target": "one.txt"}), "test")
    if mutation == "expiry":
        await approval_pool.execute("UPDATE hitl_requests SET expires_at=clock_timestamp()-interval '1 second' WHERE id=$1", request_id)
    elif mutation == "params":
        await approval_pool.execute("UPDATE hitl_requests SET params='{}' WHERE id=$1", request_id)
    elif mutation == "null_params":
        await approval_pool.execute("UPDATE hitl_requests SET params='null' WHERE id=$1", request_id)
    else:
        await approval_pool.execute("UPDATE hitl_requests SET action_type='delete' WHERE id=$1", request_id)
    status, snapshot = await manager.resolve(request_id, 1, True)
    assert status == "expired"
    assert snapshot is None
    assert (await manager.resolve(request_id, 1, True))[0] == "unavailable"


@pytest.mark.asyncio
async def test_wrong_user_cannot_consume_and_rejection_is_final(approval_pool):
    manager = PostgresApprovalManager(approval_pool)
    request_id = await manager.create(1, ActionSnapshot.capture("write", {}), "test")
    assert (await manager.resolve(request_id, 2, True))[0] == "unavailable"
    assert (await manager.resolve(request_id, 1, False)) == ("rejected", None)
    assert (await manager.resolve(request_id, 1, True))[0] == "unavailable"


@pytest.mark.asyncio
async def test_restart_does_not_allow_reusing_accepted_request(approval_pool):
    first = PostgresApprovalManager(approval_pool)
    request_id = await first.create(1, ActionSnapshot.capture("write", {}), "test")
    assert (await first.resolve(request_id, 1, True))[0] == "approved"
    restarted = PostgresApprovalManager(approval_pool)
    assert (await restarted.resolve(request_id, 1, True))[0] == "unavailable"


@pytest.mark.asyncio
async def test_failed_migration_rolls_back_ddl_and_version(approval_pool, monkeypatch):
    broken = (2, "ALTER TABLE hitl_requests ADD COLUMN test_rollback TEXT; SELECT 1/0;")
    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS + (broken,))
    with pytest.raises(asyncpg.DivisionByZeroError):
        await apply_migrations(approval_pool)
    assert not await approval_pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='hitl_requests' AND column_name='test_rollback')"
    )
    assert await approval_pool.fetchval("SELECT count(*) FROM lyci_schema_migrations") == 1


@pytest.mark.asyncio
async def test_changed_migration_checksum_is_rejected(approval_pool):
    await approval_pool.execute("UPDATE lyci_schema_migrations SET checksum='modified'")
    with pytest.raises(RuntimeError, match="миграции"):
        await apply_migrations(approval_pool)


@pytest.mark.asyncio
async def test_failure_after_approval_does_not_repeat_tool(approval_pool):
    calls = []

    async def run(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("simulated tool failure")

    engine = OODAOrchestrator(AppConfig(), None, None, approval_pool,
                              documents=None, facts=None, episodes=None, goals=None,
                              tools=SimpleNamespace(run=run), notify=None)
    request_id = await engine._enqueue_hitl(Observation(1, "создай файл"), "write", {}, "test")
    with pytest.raises(RuntimeError, match="simulated"):
        await engine.resolve_hitl(request_id, 1, True)
    assert not (await engine.resolve_hitl(request_id, 1, True))["ok"]
    assert len(calls) == 1
