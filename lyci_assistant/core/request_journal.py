"""Private lifecycle metadata. No prompts, tool arguments, results or credentials.

One live runtime owns a journal. Every admission is committed before execution;
an unclean exit records uncertainty, never permission to replay an operation.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import sys
import threading
from uuid import uuid4


class RequestJournal:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._owner = self.path.with_suffix(self.path.suffix + '.lock').open('a+b')
        try:
            self._owner.seek(0)
            if sys.platform == 'win32':
                import msvcrt
                if self.path.with_suffix(self.path.suffix + '.lock').stat().st_size == 0:
                    self._owner.write(b'\0')
                    self._owner.flush()
                    self._owner.seek(0)
                msvcrt.locking(self._owner.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._owner.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._initialize()
        except BaseException:
            self._owner.close()
            raise

    @contextmanager
    def _transaction(self):
        with self._lock:
            if self._owner.closed:
                raise RuntimeError('Журнал запросов закрыт')
            connection = sqlite3.connect(self.path, timeout=10)
            connection.row_factory = sqlite3.Row
            try:
                connection.execute('PRAGMA synchronous=FULL')
                with connection:
                    yield connection
            finally:
                connection.close()

    def _initialize(self) -> None:
        with self._transaction() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2):
                raise RuntimeError('Неподдерживаемая версия журнала запросов')
            if version == 1:
                backup = self.path.with_suffix(self.path.suffix + '.v1.bak')
                if backup.exists():
                    backup = self.path.with_suffix(self.path.suffix + '.v1.' + uuid4().hex + '.bak')
                if not backup.exists():
                    with sqlite3.connect(backup) as saved:
                        db.backup(saved)
                        assert saved.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
                        with sqlite3.connect(':memory:') as restored:
                            saved.backup(restored)
                            assert restored.execute('SELECT COUNT(*) FROM requests').fetchone()[0] == db.execute('SELECT COUNT(*) FROM requests').fetchone()[0]
            db.execute('CREATE TABLE IF NOT EXISTS requests (request_id TEXT PRIMARY KEY, turn_id INTEGER NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, created_at TEXT NOT NULL DEFAULT (strftime(\'%Y-%m-%dT%H:%M:%fZ\',\'now\')), kind TEXT NOT NULL, request_id TEXT NOT NULL, action_id TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS actions (action_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, action TEXT NOT NULL, state TEXT NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS actions_request ON actions(request_id)')
            db.execute('CREATE TABLE IF NOT EXISTS approvals (approval_id TEXT PRIMARY KEY, action_id TEXT NOT NULL, correlation_id TEXT NOT NULL, state TEXT NOT NULL)')
            for row in db.execute("SELECT * FROM approvals WHERE state IN ('pending','approved')").fetchall():
                db.execute("UPDATE approvals SET state='expired' WHERE approval_id=?", (row['approval_id'],))
                db.execute('INSERT INTO events(kind,request_id,action_id) VALUES(?,?,?)', ('approval.expired', row['correlation_id'], row['action_id']))
            for row in db.execute("SELECT payload FROM requests WHERE state IN ('running','cancelling')").fetchall():
                payload = json.loads(row['payload'])
                payload.update(state='interrupted', duration_ms=None, recovery_reason='process_restart')
                self._write(db, 'turn.interrupted', payload)
            for row in db.execute("SELECT action_id, request_id FROM actions WHERE state='running'").fetchall():
                db.execute("UPDATE actions SET state='unknown' WHERE action_id=?", (row['action_id'],))
                db.execute('INSERT INTO events(kind,request_id,action_id) VALUES(?,?,?)', ('action.unknown', row['request_id'], row['action_id']))
            db.execute('PRAGMA user_version=2')

    @staticmethod
    def _write(db, kind: str, payload: dict, *, insert: bool = False) -> None:
        # Explicit whitelist prevents accidentally persisting a reply/secret.
        safe = {key: payload.get(key) for key in ('request_id', 'correlation_id', 'turn_id', 'source', 'state', 'duration_ms', 'cancel_reason', 'recovery_reason')}
        values = (safe['request_id'], safe['turn_id'], safe['state'], json.dumps(safe))
        if insert:
            db.execute('INSERT INTO requests VALUES(?,?,?,?)', values)
        else:
            db.execute('UPDATE requests SET turn_id=?,state=?,payload=? WHERE request_id=?', values[1:] + values[:1])
        db.execute('INSERT INTO events(kind,request_id) VALUES(?,?)', (kind, safe['request_id']))

    def record(self, kind: str, payload: dict, *, insert: bool = False) -> None:
        with self._transaction() as db:
            self._write(db, kind, payload, insert=insert)

    def snapshot(self, request_id: str) -> dict | None:
        with self._transaction() as db:
            row = db.execute('SELECT payload FROM requests WHERE request_id=?', (request_id,)).fetchone()
            return json.loads(row['payload']) if row else None

    def counter(self) -> int:
        with self._transaction() as db:
            return db.execute('SELECT COALESCE(MAX(turn_id),0) FROM requests').fetchone()[0]

    def start_action(self, request_id: str, action: str, action_id: str | None = None) -> str:
        action_id = action_id or str(uuid4())
        with self._transaction() as db:
            db.execute('INSERT INTO actions VALUES(?,?,?,?)', (action_id, request_id, action, 'running'))
            db.execute('INSERT INTO events(kind,request_id,action_id) VALUES(?,?,?)', ('action.started', request_id, action_id))
        return action_id

    def finish_action(self, request_id: str, action_id: str, state: str) -> None:
        with self._transaction() as db:
            db.execute('UPDATE actions SET state=? WHERE action_id=? AND request_id=?', (state, action_id, request_id))
            db.execute('INSERT INTO events(kind,request_id,action_id) VALUES(?,?,?)', ('action.' + state, request_id, action_id))

    def actions(self, request_id: str) -> list[dict]:
        with self._transaction() as db:
            return [dict(row) for row in db.execute('SELECT action_id,action,state FROM actions WHERE request_id=? ORDER BY rowid', (request_id,))]

    def close(self) -> None:
        with self._lock:
            self._owner.close()

    def approval_transition(self, approval_id, action_id, correlation_id, state):
        with self._transaction() as db:
            if state == 'pending':
                db.execute('INSERT INTO approvals VALUES(?,?,?,?)', (approval_id, action_id, correlation_id, state))
            else:
                db.execute('UPDATE approvals SET state=? WHERE approval_id=? AND action_id=?', (state, approval_id, action_id))
            db.execute('INSERT INTO events(kind,request_id,action_id) VALUES(?,?,?)', ('approval.' + state, correlation_id, action_id))

    def action_trace(self, action_id):
        with self._transaction() as db:
            actions = [dict(row) for row in db.execute('SELECT action_id,request_id AS correlation_id,action,state FROM actions WHERE action_id=?', (action_id,))]
            approvals = [dict(row) for row in db.execute('SELECT * FROM approvals WHERE action_id=?', (action_id,))]
            events = [dict(row) for row in db.execute('SELECT seq,created_at,kind FROM events WHERE action_id=? ORDER BY seq', (action_id,))]
            return {'actions': actions, 'approvals': approvals, 'events': events}
