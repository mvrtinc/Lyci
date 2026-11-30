"""Transactional metadata for actions, permission decisions and recovery."""

from .action_trace import ActionUncertain
from contextlib import asynccontextmanager
import asyncio
import time


class ActionAudit:
    def __init__(self, pool):
        self.pool = pool
        self._owner = None

    async def start(self):
        self._owner = await self.pool.acquire()
        try:
            # A killed process may have exited before PostgreSQL has handled
            # EOF on its socket. Wait briefly for that owner, without touching
            # its records or retrying any action.
            deadline = time.monotonic() + 3
            while True:
                locked = await self._owner.fetchval(
                    "SELECT pg_try_advisory_lock(hashtext(current_schema()), 7391823)"
                )
                if locked or time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.05)
            if not locked:
                raise RuntimeError("Аудит уже принадлежит другому процессу")
            async with self._owner.transaction():
                rows = await self._owner.fetch(
                    "UPDATE action_runs SET state='unknown', updated_at=clock_timestamp() WHERE state IN ('running','approved') RETURNING action_id,correlation_id,user_id"
                )
                for row in rows:
                    await self.event(
                        self._owner,
                        row["action_id"],
                        row["correlation_id"],
                        row["user_id"],
                        "action.unknown",
                    )
        except BaseException:
            await self.close()
            raise

    async def close(self):
        if self._owner is not None:
            owner, self._owner = self._owner, None
            try:
                await owner.execute(
                    "SELECT pg_advisory_unlock(hashtext(current_schema()), 7391823)"
                )
            finally:
                await self.pool.release(owner)

    @staticmethod
    async def event(db, action_id, correlation_id, user_id, kind, approval_id=None):
        await db.execute(
            "INSERT INTO action_events(action_id,correlation_id,user_id,kind,approval_id) VALUES($1,$2,$3,$4,$5)",
            action_id,
            correlation_id,
            user_id,
            kind,
            approval_id,
        )

    async def propose(
        self, db, trace, user_id, action_type, action_hash, *, state="proposed"
    ):
        row = await db.fetchrow(
            """INSERT INTO action_runs(action_id,correlation_id,request_id,user_id,action_type,action_hash,state,is_proactive)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT DO NOTHING RETURNING action_id""",
            trace.action_id,
            trace.correlation_id,
            trace.request_id,
            user_id,
            action_type,
            action_hash,
            state,
            trace.is_proactive,
        )
        if row is None:
            raise ActionUncertain("Действие уже зарегистрировано; повтор запрещён")
        await self.event(
            db, trace.action_id, trace.correlation_id, user_id, "action." + state
        )

    async def claim(self, trace, user_id, action_type, action_hash):
        async with self.pool.acquire() as db:
            async with db.transaction():
                row = await db.fetchrow(
                    """UPDATE action_runs SET state='running',updated_at=clock_timestamp()
                    WHERE action_id=$1 AND user_id=$2 AND action_type=$3 AND action_hash=$4
                    AND state IN ('proposed','approved') RETURNING action_id""",
                    trace.action_id,
                    user_id,
                    action_type,
                    action_hash,
                )
                if row is None:
                    raise ActionUncertain(
                        "Действие уже принято или его параметры изменились"
                    )
                await self.event(
                    db, trace.action_id, trace.correlation_id, user_id, "action.running"
                )

    async def finish(self, trace, user_id, state):
        async with self.pool.acquire() as db:
            async with db.transaction():
                row = await db.fetchrow(
                    "UPDATE action_runs SET state=$3,updated_at=clock_timestamp() WHERE action_id=$1 AND user_id=$2 AND state='running' RETURNING action_id",
                    trace.action_id,
                    user_id,
                    state,
                )
                if row is None:
                    raise ActionUncertain("Результат действия не удалось зафиксировать")
                await self.event(
                    db,
                    trace.action_id,
                    trace.correlation_id,
                    user_id,
                    "action." + state,
                )

    async def trace(self, user_id, action_id):
        row = await self.pool.fetchrow(
            "SELECT action_id,correlation_id,request_id,action_type,state,is_proactive,created_at,updated_at FROM action_runs WHERE action_id=$1 AND user_id=$2",
            action_id,
            user_id,
        )
        if row is None:
            return None
        events = await self.pool.fetch(
            "SELECT kind,approval_id,created_at FROM action_events WHERE action_id=$1 AND user_id=$2 ORDER BY id",
            action_id,
            user_id,
        )
        return {**dict(row), "events": [dict(event) for event in events]}

    @asynccontextmanager
    async def operation(self, trace, user_id, action_type, action_hash):
        async with self.pool.acquire() as db:
            async with db.transaction():
                await self.propose(db, trace, user_id, action_type, action_hash)
        await self.claim(trace, user_id, action_type, action_hash)
        try:
            yield
        except BaseException as exc:
            try:
                await self.finish(trace, user_id, "unknown")
            finally:
                raise ActionUncertain("Результат фонового действия неизвестен") from exc
        else:
            try:
                await self.finish(trace, user_id, "completed")
            except Exception as exc:
                raise ActionUncertain(
                    "Не удалось сохранить результат фонового действия"
                ) from exc
