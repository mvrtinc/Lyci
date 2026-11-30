"""Подтверждения точного действия с однократным принятием и TTL."""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from .db import jsonb
from .action_trace import ActionTrace, current_trace, trace_scope
from .action_audit import ActionAudit


def _normalize(value: Any) -> Any:
    # JSONB может вернуть 1 вместо 1.0. Такие числа обозначают один параметр.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    return value


def _ttl(seconds: float) -> float:
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Срок подтверждения должен быть конечным и положительным")
    return seconds


@dataclass(frozen=True)
class ActionSnapshot:
    action_type: str
    params_json: str
    trace: ActionTrace | None = None

    @classmethod
    def capture(cls, action_type: str, params: dict) -> ActionSnapshot:
        if not action_type or not isinstance(params, dict):
            raise ValueError("Нужны имя действия и объект параметров")
        # JSON round-trip также отделяет snapshot от изменяемого объекта caller.
        encoded = json.dumps(params, ensure_ascii=False, allow_nan=False)
        canonical = json.dumps(
            _normalize(json.loads(encoded)),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        return cls(action_type, canonical)

    @property
    def params(self) -> dict:
        return json.loads(self.params_json)

    @property
    def action_hash(self) -> str:
        payload = json.dumps([self.action_type, self.params_json], ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def decision_status(*, expired: bool, matches: bool, approved: bool) -> str:
    # Изменённый или устаревший запрос нельзя переиспользовать.
    if expired or not matches:
        return "expired"
    return "approved" if approved else "rejected"


@dataclass
class PendingApproval:
    snapshot: ActionSnapshot
    deadline: float
    event: threading.Event = field(default_factory=threading.Event)
    status: str = "pending"
    transition: Any = None


class ApprovalManager:
    """Синхронный адаптер для ожидающих FileManager/SystemController."""

    def __init__(self) -> None:
        self._pending: dict[str, PendingApproval] = {}
        self._lock = threading.Lock()

    def create(
        self, snapshot: ActionSnapshot, ttl_seconds: float, *, transition=None
    ) -> str:
        deadline = time.monotonic() + _ttl(ttl_seconds)
        request_id = uuid.uuid4().hex
        with self._lock:
            if transition is not None:
                transition(request_id, "pending")
            self._pending[request_id] = PendingApproval(
                snapshot, deadline, transition=transition
            )
        return request_id

    def resolve(self, request_id: str, approved: bool) -> bool:
        with self._lock:
            request = self._pending.get(request_id)
            if request is None or request.status != "pending":
                return False
            status = decision_status(
                expired=time.monotonic() >= request.deadline,
                matches=True,
                approved=approved,
            )
            if request.transition is not None:
                request.transition(request_id, status)
            request.status = status
            request.event.set()
            return request.status != "expired"

    def wait(self, request_id: str, snapshot: ActionSnapshot) -> bool:
        with self._lock:
            request = self._pending.get(request_id)
            if request is None:
                return False
        request.event.wait(timeout=max(0.0, request.deadline - time.monotonic()))
        with self._lock:
            if (
                request.snapshot.action_hash != snapshot.action_hash
                or time.monotonic() >= request.deadline
            ):
                request.status = "expired"
            allowed = request.status == "approved"
            if request.transition is not None and request.status in (
                "pending",
                "approved",
                "expired",
            ):
                request.transition(request_id, "consumed" if allowed else "expired")
            if allowed:
                request.status = "consumed"
            return allowed

    def discard(self, request_id: str) -> None:
        with self._lock:
            request = self._pending.pop(request_id, None)
            if request is not None:
                if request.transition is not None and request.status in (
                    "pending",
                    "approved",
                ):
                    try:
                        request.transition(request_id, "expired")
                    finally:
                        request.status = "expired"
                        request.event.set()
                request.status = "expired"
                request.event.set()

    def identity(self, request_id: str):
        with self._lock:
            pending = self._pending.get(request_id)
            return pending.snapshot.trace if pending is not None else None


class PostgresApprovalManager:
    """Блокировка строки и commit предшествуют единственному вызову tool."""

    def __init__(self, pool: Any, ttl_seconds: float = 120.0) -> None:
        self.pool = pool
        self.ttl_seconds = _ttl(ttl_seconds)
        self.audit = ActionAudit(pool)

    async def create(
        self, user_id: int, snapshot: ActionSnapshot, reason: str, *, trace=None
    ) -> int:
        with trace_scope(trace or current_trace(), action=True) as trace:
            async with self.pool.acquire() as db:
                async with db.transaction():
                    await self.audit.propose(
                        db,
                        trace,
                        user_id,
                        snapshot.action_type,
                        snapshot.action_hash,
                        state="awaiting_approval",
                    )
                    row = await db.fetchrow(
                        """INSERT INTO hitl_requests
               (user_id, action_type, params, reason, action_hash, expires_at, action_id,correlation_id,request_id,is_proactive)
               VALUES ($1, $2, $3::jsonb, $4, $5, clock_timestamp() + $6::interval,$7,$8,$9,$10)
               RETURNING id""",
                        user_id,
                        snapshot.action_type,
                        snapshot.params_json,
                        reason,
                        snapshot.action_hash,
                        timedelta(seconds=self.ttl_seconds),
                        trace.action_id,
                        trace.correlation_id,
                        trace.request_id,
                        trace.is_proactive,
                    )
                    await self.audit.event(
                        db,
                        trace.action_id,
                        trace.correlation_id,
                        user_id,
                        "approval.pending",
                        int(row["id"]),
                    )
        return int(row["id"])

    async def resolve(
        self, request_id: int, user_id: int, approved: bool
    ) -> tuple[str, ActionSnapshot | None]:
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                row = await connection.fetchrow(
                    "SELECT * FROM hitl_requests WHERE id = $1 AND user_id = $2 FOR UPDATE",
                    request_id,
                    user_id,
                )
                if row is None or row["status"] != "pending":
                    return "unavailable", None
                # clock_timestamp вызывается после получения блокировки строки.
                now = await connection.fetchval("SELECT clock_timestamp()")
                try:
                    snapshot = ActionSnapshot.capture(
                        row["action_type"], jsonb(row["params"])
                    )
                except (ValueError, TypeError):
                    snapshot = None
                status = decision_status(
                    expired=row["expires_at"] is None or now >= row["expires_at"],
                    matches=snapshot is not None
                    and snapshot.action_hash == row["action_hash"],
                    approved=approved,
                )
                run = await connection.fetchrow(
                    "SELECT * FROM action_runs WHERE action_id=$1 AND user_id=$2 FOR UPDATE",
                    row["action_id"],
                    user_id,
                )
                if (
                    run is None
                    or run["state"] != "awaiting_approval"
                    or snapshot is None
                    or run["action_hash"] != snapshot.action_hash
                    or run["action_type"] != snapshot.action_type
                    or run["correlation_id"] != row["correlation_id"]
                ):
                    status = "expired"
                await connection.execute(
                    """UPDATE hitl_requests SET status = $2, resolved_at = clock_timestamp(),
                       resolved_by = 'user' WHERE id = $1""",
                    request_id,
                    status,
                )
                if run is not None and run["state"] == "awaiting_approval":
                    await connection.execute(
                        "UPDATE action_runs SET state=$2,updated_at=clock_timestamp() WHERE action_id=$1",
                        run["action_id"],
                        status,
                    )
                    await self.audit.event(
                        connection,
                        run["action_id"],
                        run["correlation_id"],
                        user_id,
                        "approval." + status,
                        request_id,
                    )
                if status == "approved":
                    snapshot = replace(
                        snapshot,
                        trace=ActionTrace(
                            run["correlation_id"],
                            run["action_id"],
                            run["request_id"],
                            run["is_proactive"],
                        ),
                    )
        return status, snapshot if status == "approved" else None

    async def identity(self, request_id, user_id):
        row = await self.pool.fetchrow(
            "SELECT correlation_id,action_id,request_id,is_proactive FROM hitl_requests WHERE id=$1 AND user_id=$2",
            request_id,
            user_id,
        )
        return (
            ActionTrace(**dict(row)).payload()
            if row is not None and row["correlation_id"]
            else {}
        )
