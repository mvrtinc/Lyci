"""Реальный PostgreSQL, только временная изолированная тестовая схема."""
import asyncio
import os
import uuid
import sys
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
from assistant.action_audit import ActionAudit
from assistant.action_trace import ActionTrace, ActionUncertain, trace_scope
from assistant.tools.registry import ToolRegistry, ToolSpec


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
        await pool.execute('CREATE TABLE goals(id BIGINT PRIMARY KEY)')
        await pool.execute(source[source.index('CREATE TABLE IF NOT EXISTS actions_log'):source.index('-- 7. hitl_requests')])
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
    assert await approval_pool.fetchval("SELECT count(*) FROM lyci_schema_migrations") == 2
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
    broken = (3, "ALTER TABLE hitl_requests ADD COLUMN test_rollback TEXT; SELECT 1/0;")
    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS + (broken,))
    with pytest.raises(asyncpg.DivisionByZeroError):
        await apply_migrations(approval_pool)
    assert not await approval_pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='hitl_requests' AND column_name='test_rollback')"
    )
    assert await approval_pool.fetchval("SELECT count(*) FROM lyci_schema_migrations") == 2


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


def audited_engine(pool, fn):
    registry = ToolRegistry(pool)
    registry.audit = ActionAudit(pool)
    registry.register(ToolSpec('create_file', '', fn=fn))
    return OODAOrchestrator(AppConfig(), None, None, pool, documents=None, facts=None,
                           episodes=None, goals=None, tools=registry, notify=None)


@pytest.mark.asyncio
async def test_permission_and_single_execution_have_one_durable_identity(approval_pool):
    calls = []

    async def effect(params):
        calls.append(params)
        await asyncio.sleep(0.01)
        return {'ok': True}

    engine = audited_engine(approval_pool, effect)
    correlation = str(uuid.uuid4())
    with trace_scope(ActionTrace(correlation, request_id=correlation, is_proactive=True)):
        identifier = await engine._enqueue_hitl(Observation(1, '', is_proactive=True), 'create_file', {'path': 'one'}, 'test')
    row = await approval_pool.fetchrow('SELECT * FROM hitl_requests WHERE id=$1', identifier)
    answers = await asyncio.gather(*(engine.resolve_hitl(identifier, 1, True) for _ in range(12)))
    assert sum(answer['ok'] for answer in answers) == 1 and len(calls) == 1
    trace = await engine.tools.audit.trace(1, row['action_id'])
    assert trace['state'] == 'completed' and trace['correlation_id'] == correlation
    assert trace['request_id'] == correlation and trace['is_proactive']
    assert [event['kind'] for event in trace['events']] == ['action.awaiting_approval', 'approval.pending', 'approval.approved', 'action.running', 'action.completed']
    assert await engine.tools.audit.trace(2, row['action_id']) is None
    logs = await approval_pool.fetch('SELECT action_id,correlation_id FROM actions_log')
    assert logs and all(log['action_id'] == row['action_id'] and log['correlation_id'] == correlation for log in logs)


@pytest.mark.asyncio
async def test_recovery_marks_consumed_permission_unknown_and_never_replays(approval_pool):
    manager = PostgresApprovalManager(approval_pool)
    identifier = await manager.create(1, ActionSnapshot.capture('create_file', {'path': 'one'}), '')
    _, snapshot = await manager.resolve(identifier, 1, True)
    audit = ActionAudit(approval_pool)
    await audit.start()
    try:
        assert (await audit.trace(1, snapshot.trace.action_id))['state'] == 'unknown'
        calls = []

        async def effect(params):
            calls.append(True)

        engine = audited_engine(approval_pool, effect)
        assert not (await engine.resolve_hitl(identifier, 1, True))['ok']
        with pytest.raises(ActionUncertain):
            await engine.tools.run(trace=snapshot.trace, approved_action=True, user_id=1, action_type='create_file', params=snapshot.params, autonomy_level=4, risk_action_types=())
        assert not calls
        competing = ActionAudit(approval_pool)
        with pytest.raises(RuntimeError, match='другому'):
            await competing.start()
    finally:
        await audit.close()


@pytest.mark.asyncio
async def test_pending_permission_survives_restart_with_same_identity(approval_pool):
    manager = PostgresApprovalManager(approval_pool)
    identifier = await manager.create(1, ActionSnapshot.capture('create_file', {}), '')
    before = await approval_pool.fetchval('SELECT action_id FROM hitl_requests WHERE id=$1', identifier)
    audit = ActionAudit(approval_pool)
    await audit.start()
    try:
        status, snapshot = await PostgresApprovalManager(approval_pool).resolve(identifier, 1, True)
        assert status == 'approved' and snapshot.trace.action_id == before
    finally:
        await audit.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['effect', 'result'])
async def test_unknown_outcomes_stop_execution_without_retry(approval_pool, monkeypatch, fault):
    calls = []

    async def effect(params):
        calls.append(True)
        if fault == 'effect':
            raise OSError('operation may already have happened')
        return {'ok': True}

    engine = audited_engine(approval_pool, effect)
    if fault == 'result':
        async def fail(*args):
            raise OSError('disk full')
        monkeypatch.setattr(engine.tools.audit, 'finish', fail)
    identity = ActionTrace(str(uuid.uuid4()), str(uuid.uuid4()), is_proactive=True)
    kwargs = dict(trace=identity, user_id=1, action_type='create_file', params={}, autonomy_level=4, risk_action_types=(), is_proactive=True)
    with pytest.raises(ActionUncertain):
        await engine.tools.run(**kwargs)
    with pytest.raises(ActionUncertain):
        await engine.tools.run(**kwargs)
    assert calls == [True]
    state = (await ActionAudit(approval_pool).trace(1, identity.action_id))['state']
    assert state == ('unknown' if fault == 'effect' else 'running')


@pytest.mark.asyncio
async def test_expired_permission_records_decision_without_effect(approval_pool):
    manager = PostgresApprovalManager(approval_pool)
    identifier = await manager.create(1, ActionSnapshot.capture('create_file', {}), '')
    await approval_pool.execute("UPDATE hitl_requests SET expires_at=clock_timestamp()-interval '1 second' WHERE id=$1", identifier)
    assert (await manager.resolve(identifier, 1, True))[0] == 'expired'
    action_id = await approval_pool.fetchval('SELECT action_id FROM hitl_requests WHERE id=$1', identifier)
    trace = await manager.audit.trace(1, action_id)
    assert trace['state'] == 'expired' and trace['events'][-1]['kind'] == 'approval.expired'


@pytest.mark.asyncio
async def test_uncommitted_approval_decision_cannot_run_tool(approval_pool):
    manager = PostgresApprovalManager(approval_pool)
    identifier = await manager.create(1, ActionSnapshot.capture('create_file', {}), '')
    await approval_pool.execute("""CREATE FUNCTION fail_decision() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'test storage failure'; END $$;
        CREATE TRIGGER reject_decision BEFORE INSERT ON action_events FOR EACH ROW WHEN (NEW.kind='approval.approved') EXECUTE FUNCTION fail_decision();""")
    with pytest.raises(asyncpg.RaiseError):
        await manager.resolve(identifier, 1, True)
    assert await approval_pool.fetchval('SELECT status FROM hitl_requests WHERE id=$1', identifier) == 'pending'
    assert await approval_pool.fetchval("SELECT state FROM action_runs WHERE action_id=(SELECT action_id FROM hitl_requests WHERE id=$1)", identifier) == 'awaiting_approval'


@pytest.mark.asyncio
async def test_real_process_crash_after_side_effect_does_not_repeat_action(approval_pool, tmp_path):
    schema = await approval_pool.fetchval('SELECT current_schema()')
    identity = ActionTrace(str(uuid.uuid4()), str(uuid.uuid4()), is_proactive=True)
    marker = tmp_path / 'effect.txt'
    code = '''
import asyncio,os
from pathlib import Path
import asyncpg
from assistant.action_audit import ActionAudit
from assistant.action_trace import ActionTrace
from assistant.tools.registry import ToolRegistry,ToolSpec
async def main():
    pool=await asyncpg.create_pool(os.environ['LYCI_TEST_DATABASE_URL'],server_settings={'search_path':os.environ['TEST_SCHEMA']})
    audit=ActionAudit(pool)
    await audit.start()
    async def effect(params):
        Path(os.environ['TEST_MARKER']).write_text('once')
        os._exit(19)
    tools=ToolRegistry(pool); tools.audit=audit
    tools.register(ToolSpec('create_file','',fn=effect))
    trace=ActionTrace(os.environ['TEST_CORRELATION'],os.environ['TEST_ACTION'],is_proactive=True)
    await tools.run(trace=trace,user_id=1,action_type='create_file',params={},autonomy_level=4,risk_action_types=(),is_proactive=True)
asyncio.run(main())
'''
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'), TEST_SCHEMA=schema,
               TEST_MARKER=str(marker), TEST_CORRELATION=identity.correlation_id, TEST_ACTION=identity.action_id)
    process = await asyncio.create_subprocess_exec(sys.executable, '-c', code, env=env)
    assert await asyncio.wait_for(process.wait(), 30) == 19
    audit = ActionAudit(approval_pool)
    await audit.start()
    try:
        assert (await audit.trace(1, identity.action_id))['state'] == 'unknown'
        calls = []

        async def effect(params):
            calls.append(True)

        tools = audited_engine(approval_pool, effect).tools
        with pytest.raises(ActionUncertain):
            await tools.run(trace=identity, user_id=1, action_type='create_file', params={}, autonomy_level=4, risk_action_types=())
        assert not calls and marker.read_text() == 'once'
    finally:
        await audit.close()


@pytest.mark.asyncio
async def test_background_approval_and_desktop_confirmation_share_history(approval_pool, tmp_path):
    from core.request_journal import RequestJournal
    from core.requests import RequestRuntime, action_context
    from core.file_tools import FileManager
    from api.service import ApiService
    from api.events import EventHub
    from config import AppConfig as HostConfig

    journal = RequestJournal(tmp_path / 'journal.sqlite3')
    bridge = SimpleNamespace(enabled=True, loop=asyncio.get_running_loop(), assistant_obj=SimpleNamespace(pool=approval_pool))
    events = EventHub()
    events.bind_loop(asyncio.get_running_loop())
    service = ApiService(HostConfig(), SimpleNamespace(requests=RequestRuntime(journal=journal), proactive=bridge), events)
    files = FileManager(tmp_path, confirm_callback=service.confirm)

    async def effect(params):
        return await asyncio.to_thread(files.create_file, 'once.txt', 'one effect')

    engine = audited_engine(approval_pool, effect)
    engine.tools.execution_context = lambda name: action_context(name, journal=journal)
    original = str(uuid.uuid4())
    with trace_scope(ActionTrace(original, request_id=original, is_proactive=True)):
        identifier = await engine._enqueue_hitl(Observation(1, ''), 'create_file', {}, '')
    task = asyncio.create_task(engine.resolve_hitl(identifier, 1, True))
    try:
        for _ in range(200):
            if events.snapshot()['confirms']:
                break
            await asyncio.sleep(0.005)
        confirmation = events.snapshot()['confirms'][0]
        assert confirmation['correlation_id'] == original
        assert 'request_id' not in confirmation  # origin is not a live execution owner
        assert service.resolve_confirm(confirmation['id'], True)
        result = await task
        assert result['action_id'] == confirmation['action_id']
        history = await service.action_trace(result['action_id'])
        assert history['action']['state'] == 'completed'
        assert history['local']['approvals'][0]['state'] == 'consumed'
        assert len(history['local']['actions']) == 1  # nested wrappers do not duplicate it
        assert not (await engine.resolve_hitl(identifier, 1, True))['ok']
        assert (tmp_path / 'once.txt').read_text() == 'one effect'
    finally:
        if not task.done():
            for confirmation in events.snapshot()['confirms']:
                service.resolve_confirm(confirmation['id'], False)
            await task
        journal.close()
