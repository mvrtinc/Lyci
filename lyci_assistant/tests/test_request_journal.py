"""Restart and storage faults must never replay desktop side effects."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading

import pytest

from core.file_tools import FileManager
from core.request_journal import RequestJournal
from core.requests import (
    RequestAlreadySeen, RequestBusy, RequestCancelled, RequestRuntime,
    action_context, request_context,
)


def test_completed_ids_and_early_stop_survive_restart_and_cache_eviction(tmp_path):
    path = tmp_path / 'journal.sqlite3'
    journal = RequestJournal(path)
    runtime = RequestRuntime(journal=journal)
    runtime.cancel('early', remember_unknown=True)
    for index in range(105):
        request = runtime.begin(request_id=str(index))
        runtime.execute(request, lambda: 'private reply')
    assert runtime.snapshot('0')['state'] == 'completed'
    journal.close()
    journal = RequestJournal(path)
    try:
        restored = RequestRuntime(journal=journal)
        for identifier in ('early', '0', '104'):
            with pytest.raises(RequestAlreadySeen):
                restored.begin(request_id=identifier)
        assert restored.cancel('0', remember_unknown=True)['state'] == 'completed'
        assert restored.snapshot('early')['state'] == 'cancelled'
        next_request = restored.begin()
        assert next_request.turn_id == 106
        restored.execute(next_request, lambda: None)
    finally:
        journal.close()
    assert b'private reply' not in path.read_bytes()


@pytest.mark.parametrize('cancel_first', [False, True])
def test_hard_exit_recovers_uncertainty_without_replaying_file_write(tmp_path, cancel_first):
    path = tmp_path / 'journal.sqlite3'
    marker = tmp_path / 'effect.txt'
    script = '''
import os, sys
from pathlib import Path
from core.request_journal import RequestJournal
from core.requests import RequestRuntime, request_context, action_context
journal = RequestJournal(Path(sys.argv[1]))
runtime = RequestRuntime(journal=journal)
request = runtime.begin(request_id='crashed')
with request_context(request), action_context('system.create_file'):
    Path(sys.argv[2]).write_text('once')
    if sys.argv[3] == 'True':
        runtime.cancel(request.request_id)
    os._exit(17)
'''
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    result = subprocess.run([sys.executable, '-c', script, str(path), str(marker), str(cancel_first)], env=env, timeout=15)
    assert result.returncode == 17
    journal = RequestJournal(path)
    try:
        runtime = RequestRuntime(journal=journal)
        snapshot = runtime.snapshot('crashed')
        assert snapshot['state'] == 'interrupted'
        assert snapshot['recovery_reason'] == 'process_restart'
        assert runtime.snapshot() is None
        assert journal.actions('crashed')[0]['state'] == 'unknown'
        with pytest.raises(RequestAlreadySeen):
            runtime.begin(request_id='crashed')
        fresh = runtime.begin(request_id='fresh')
        runtime.execute(fresh, lambda: None)
        assert marker.read_text() == 'once'
    finally:
        journal.close()


def test_second_live_owner_cannot_recover_an_active_runtime(tmp_path):
    path = tmp_path / 'journal.sqlite3'
    journal = RequestJournal(path)
    try:
        runtime = RequestRuntime(journal=journal)
        request = runtime.begin()
        with pytest.raises(OSError):
            RequestJournal(path)
        assert runtime.snapshot(request.request_id)['state'] == 'running'
        runtime.execute(request, lambda: None)
    finally:
        journal.close()


def test_intent_failure_prevents_admission_and_file_side_effects(tmp_path, monkeypatch):
    journal = RequestJournal(tmp_path / 'journal.sqlite3')
    runtime = RequestRuntime(journal=journal)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(journal, 'record', lambda *a, **kw: (_ for _ in ()).throw(OSError('disk full')))
            with pytest.raises(OSError):
                runtime.begin(request_id='not-admitted')
        assert runtime.snapshot() is None
        request = runtime.begin()
        files = FileManager(tmp_path, confirm_callback=lambda *a: True)
        monkeypatch.setattr(journal, 'start_action', lambda *a: (_ for _ in ()).throw(OSError('disk full')))
        with pytest.raises(RequestCancelled):
            runtime.execute(request, files.create_file, 'never.txt', 'private content')
        assert not (tmp_path / 'never.txt').exists()
        assert runtime.snapshot(request.request_id)['cancel_reason'] == 'journal_error'
    finally:
        journal.close()


def test_terminal_commit_failure_keeps_executor_owned(tmp_path, monkeypatch):
    journal = RequestJournal(tmp_path / 'journal.sqlite3')
    runtime = RequestRuntime(journal=journal)
    try:
        request = runtime.begin()
        monkeypatch.setattr(journal, 'record', lambda *a, **kw: (_ for _ in ()).throw(OSError('disk full')))
        with pytest.raises(OSError):
            runtime.execute(request, lambda: 'done')
        with pytest.raises(RequestBusy):
            runtime.begin()
        assert journal.snapshot(request.request_id)['state'] == 'running'
    finally:
        journal.close()


def test_action_outcomes_and_metadata_only_storage(tmp_path):
    path = tmp_path / 'journal.sqlite3'
    journal = RequestJournal(path)
    runtime = RequestRuntime(journal=journal)
    files = FileManager(tmp_path, confirm_callback=lambda *a: True)
    try:
        request = runtime.begin()

        def work():
            assert files.create_file('secret-filename.txt', 'secret-content')['ok']
            assert not files.create_file('secret-filename.txt', 'secret-content')['ok']
            try:
                with action_context('test.ambiguous'):
                    raise ValueError('secret-error')
            except ValueError:
                pass

        with pytest.raises(RequestCancelled):
            runtime.execute(request, work)
        actions = journal.actions(request.request_id)
        assert [a['state'] for a in actions] == ['completed', 'failed', 'unknown']
        assert len({a['action_id'] for a in actions}) == 3
        with sqlite3.connect(path) as db:
            assert db.execute('SELECT COUNT(*) FROM events').fetchone()[0] == 8
    finally:
        journal.close()
    data = path.read_bytes()
    for secret in (b'secret-content', b'secret-filename', b'secret-error'):
        assert secret not in data


def test_cancellation_still_stops_audio_when_journal_write_fails(tmp_path, monkeypatch):
    journal = RequestJournal(tmp_path / 'journal.sqlite3')
    runtime = RequestRuntime(journal=journal)
    try:
        request = runtime.begin()
        stopped = []
        with request.on_cancel(lambda: stopped.append(True)):
            monkeypatch.setattr(journal, 'record', lambda *a, **kw: (_ for _ in ()).throw(OSError('disk full')))
            with pytest.raises(OSError):
                runtime.cancel(request.request_id)
        assert stopped == [True] and request.cancelled.is_set()
        with pytest.raises(RequestBusy):
            runtime.begin()
    finally:
        journal.close()


def test_outcome_write_failure_does_not_allow_fallback_action(tmp_path, monkeypatch):
    journal = RequestJournal(tmp_path / 'journal.sqlite3')
    runtime = RequestRuntime(journal=journal)
    try:
        request = runtime.begin()
        calls = []
        monkeypatch.setattr(journal, 'finish_action', lambda *a: (_ for _ in ()).throw(OSError('disk full')))

        def work():
            with action_context('test.effect'):
                calls.append('once')
            with action_context('test.fallback'):
                calls.append('twice')

        with pytest.raises(RequestCancelled):
            runtime.execute(request, work)
        assert calls == ['once']
        assert journal.actions(request.request_id)[0]['state'] == 'running'
        assert runtime.snapshot(request.request_id)['cancel_reason'] == 'journal_error'
    finally:
        journal.close()


@pytest.mark.asyncio
async def test_registry_scope_prevents_repeating_an_ambiguous_tool(tmp_path):
    from assistant.tools.registry import ToolRegistry, ToolSpec
    from core.requests import check_cancelled

    class Pool:
        async def execute(self, *args):
            pass

    journal = RequestJournal(tmp_path / 'journal.sqlite3')
    runtime = RequestRuntime(journal=journal)
    try:
        registry = ToolRegistry(Pool())
        registry.execution_context = action_context
        registry.before_execute = check_cancelled
        calls = []

        async def effect(params):
            calls.append('once')
            raise ValueError('operation may already have happened')

        registry.register(ToolSpec('create_file', '', fn=effect))
        request = runtime.begin()
        with request_context(request):
            with pytest.raises(RequestCancelled):
                await registry.run(user_id=1, action_type='create_file', params={}, autonomy_level=4, risk_action_types=())
            with pytest.raises(RequestCancelled):
                await registry.run(user_id=1, action_type='create_file', params={}, autonomy_level=4, risk_action_types=())
        runtime.finish(request, 'cancelled')
        assert calls == ['once']
        assert journal.actions(request.request_id)[0]['state'] == 'unknown'
    finally:
        journal.close()


def test_cross_thread_actions_share_request_correlation(tmp_path):
    journal = RequestJournal(tmp_path / 'journal.sqlite3')
    runtime = RequestRuntime(journal=journal)
    try:
        request = runtime.begin()

        def worker():
            with request_context(request), action_context('test.thread'):
                pass

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(3)
        assert not thread.is_alive()
        runtime.finish(request, 'completed')
        assert journal.actions(request.request_id)[0]['state'] == 'completed'
    finally:
        journal.close()


def test_api_exposes_recovered_state_and_actions_without_restarting_work(tmp_path):
    from types import SimpleNamespace
    from api.events import EventHub
    from api.service import ApiService
    from config import AppConfig

    path = tmp_path / 'journal.sqlite3'
    journal = RequestJournal(path)
    runtime = RequestRuntime(journal=journal)
    request = runtime.begin(request_id='interrupted')
    journal.start_action(request.request_id, 'system.create_file')
    journal.close()
    journal = RequestJournal(path)
    try:
        runtime = RequestRuntime(journal=journal)
        service = ApiService(AppConfig(), SimpleNamespace(requests=runtime), EventHub())
        state = service.request_state('interrupted')
        assert state['state'] == 'interrupted'
        assert state['actions'][0]['state'] == 'unknown'
        assert service.cancel_turn('interrupted')['state'] == 'interrupted'
        assert runtime.snapshot() is None
    finally:
        journal.close()
