"""Подтверждения точного действия с однократным принятием и TTL."""
from __future__ import annotations

import hashlib
import json
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from .db import jsonb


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

    @classmethod
    def capture(cls, action_type: str, params: dict) -> ActionSnapshot:
        if not action_type or not isinstance(params, dict):
            raise ValueError("Нужны имя действия и объект параметров")
        # JSON round-trip также отделяет snapshot от изменяемого объекта caller.
        encoded = json.dumps(params, ensure_ascii=False, allow_nan=False)
        canonical = json.dumps(_normalize(json.loads(encoded)), sort_keys=True,
                               ensure_ascii=False, separators=(",", ":"), allow_nan=False)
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


class ApprovalManager:
    """Синхронный адаптер для ожидающих FileManager/SystemController."""

    def __init__(self) -> None:
        self._pending: dict[str, PendingApproval] = {}
        self._lock = threading.Lock()

    def create(self, snapshot: ActionSnapshot, ttl_seconds: float) -> str:
        deadline = time.monotonic() + _ttl(ttl_seconds)
        request_id = uuid.uuid4().hex
        with self._lock:
            self._pending[request_id] = PendingApproval(snapshot, deadline)
        return request_id

    def resolve(self, request_id: str, approved: bool) -> bool:
        with self._lock:
            request = self._pending.get(request_id)
            if request is None or request.status != "pending":
                return False
            request.status = decision_status(
                expired=time.monotonic() >= request.deadline,
                matches=True, approved=approved,
            )
            request.event.set()
            return request.status != "expired"

    def wait(self, request_id: str, snapshot: ActionSnapshot) -> bool:
        with self._lock:
            request = self._pending.get(request_id)
            if request is None:
                return False
        request.event.wait(timeout=max(0.0, request.deadline - time.monotonic()))
        with self._lock:
            if request.snapshot.action_hash != snapshot.action_hash:
                request.status = "expired"
            allowed = request.status == "approved"
            if allowed:
                request.status = "consumed"
            return allowed

    def discard(self, request_id: str) -> None:
        with self._lock:
            request = self._pending.pop(request_id, None)
            if request is not None:
                request.status = "expired"
                request.event.set()


class PostgresApprovalManager:
    """Блокировка строки и commit предшествуют единственному вызову tool."""

    def __init__(self, pool: Any, ttl_seconds: float = 120.0) -> None:
        self.pool = pool
        self.ttl_seconds = _ttl(ttl_seconds)

    async def create(self, user_id: int, snapshot: ActionSnapshot, reason: str) -> int:
        row = await self.pool.fetchrow(
            """INSERT INTO hitl_requests
               (user_id, action_type, params, reason, action_hash, expires_at)
               VALUES ($1, $2, $3::jsonb, $4, $5, clock_timestamp() + $6::interval)
               RETURNING id""",
            user_id, snapshot.action_type, snapshot.params_json, reason,
            snapshot.action_hash, timedelta(seconds=self.ttl_seconds),
        )
        return int(row["id"])

    async def resolve(self, request_id: int, user_id: int, approved: bool) -> tuple[str, ActionSnapshot | None]:
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                row = await connection.fetchrow(
                    "SELECT * FROM hitl_requests WHERE id = $1 AND user_id = $2 FOR UPDATE",
                    request_id, user_id,
                )
                if row is None or row["status"] != "pending":
                    return "unavailable", None
                # clock_timestamp вызывается после получения блокировки строки.
                now = await connection.fetchval("SELECT clock_timestamp()")
                try:
                    snapshot = ActionSnapshot.capture(row["action_type"], jsonb(row["params"]))
                except (ValueError, TypeError):
                    snapshot = None
                status = decision_status(
                    expired=row["expires_at"] is None or now >= row["expires_at"],
                    matches=snapshot is not None and snapshot.action_hash == row["action_hash"],
                    approved=approved,
                )
                await connection.execute(
                    """UPDATE hitl_requests SET status = $2, resolved_at = clock_timestamp(),
                       resolved_by = 'user' WHERE id = $1""", request_id, status,
                )
        return status, snapshot if status == "approved" else None
