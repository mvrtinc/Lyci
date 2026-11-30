"""Сервис-обёртка API: вызывает существующий backend Люси.

Здесь нет решений ассистента. Все методы — тонкие адаптеры:
`LucyAssistant.process_text`, `ProactiveBridge.resolve_hitl`, SQL-чтение
таблиц памяти/целей/аудита, файлы диалогов и настройки `AppConfig`.

Потокобезопасность:
- HTTP-обработчики живут в asyncio-loop uvicorn;
- голосовой цикл и проактивный движок — в своих потоках;
- блокирующие вызовы уходят в `asyncio.to_thread`;
- запросы к PostgreSQL выполняются в loop проактивного движка через
  `run_coroutine_threadsafe` (asyncpg-пул нельзя дёргать из чужого loop).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException

from config import (
    DEFAULT_MODELS,
    DEFAULT_OPENAI_COMPAT_MODELS,
    DEFAULT_QWEN_MODELS,
    LLM_PROVIDERS,
    SILERO_SPEAKERS,
    TTS_ENGINES,
    TTS_VOICES,
    SECRET_FIELDS,
    AppConfig,
    llm_provider_label,
)
from gui.animations import emotion_from_text
from core.security import ActionSnapshot, ApprovalManager, register_secret
from assistant.action_trace import current_trace, trace_scope
from assistant.action_audit import ActionAudit
from core.requests import (
    RequestAlreadySeen, RequestBusy, RequestCancelled, RequestRuntime,
    check_cancelled, current_request,
)
from .errors import BackendNotReady, PUBLIC_ERROR, report_error

from .events import EventHub
from .schemas import (
    AutonomySettings,
    FactCreate,
    FactUpdate,
    GeneralSettings,
    LegacyFactCreate,
    LegacyFactUpdate,
    ModelSettings,
    ScenarioPayload,
    SearchSettings,
    VoiceSettings,
)

logger = logging.getLogger("lucy.api.service")
USER_ID = 1
CONFIRM_TIMEOUT_S = 120.0
JSON_FACT_SCOPES = {"user": "user_memory", "lucy": "lucy_memory"}
_JSON_FACTS_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# SQL-функции (выполняются в loop проактивного движка)
# ---------------------------------------------------------------------------

_FACT_FIELDS = (
    "id, subject, fact, confidence, source, times_seen, "
    "first_seen_at, last_seen_at"
)


async def _db_ping(pool: Any) -> Any:
    return await pool.fetchval("SELECT 1")


async def _db_facts(
    pool: Any, query: str | None, subject: str | None, limit: int, offset: int,
) -> list[dict]:
    rows = await pool.fetch(
        f"""
        SELECT {_FACT_FIELDS}
        FROM memory_facts
        WHERE user_id = $4 AND superseded_by IS NULL
          AND ($1::text IS NULL OR fact ILIKE '%' || $1 || '%')
          AND ($2::text IS NULL OR subject = $2)
        ORDER BY last_seen_at DESC
        LIMIT $3 OFFSET $5
        """,
        query or None, subject or None, limit, USER_ID, offset,
    )
    return [dict(r) for r in rows]


async def _db_search_facts(pool: Any, embed: Any, query: str, limit: int) -> list[dict]:
    vector = await embed.embed_one(query)
    rows = await pool.fetch(
        f"""
        SELECT {_FACT_FIELDS},
               1 - (embedding <=> $1::vector) AS similarity
        FROM memory_facts
        WHERE user_id = $3 AND embedding IS NOT NULL AND superseded_by IS NULL
        ORDER BY embedding <=> $1::vector
        LIMIT $2
        """,
        json.dumps(vector), limit, USER_ID,
    )
    return [dict(r) for r in rows]


async def _db_add_fact(
    pool: Any, embed: Any, fact: str, subject: str, confidence: float,
) -> dict:
    from assistant.memory.facts import normalize_fact

    vector = await embed.embed_one(fact)
    row = await pool.fetchrow(
        f"""
        INSERT INTO memory_facts
            (user_id, subject, fact, fact_norm, embedding, confidence, source)
        VALUES ($1, $2, $3, $4, $5::vector, $6, 'manual')
        ON CONFLICT (user_id, fact_norm) DO UPDATE SET
            fact = EXCLUDED.fact,
            confidence = GREATEST(memory_facts.confidence, EXCLUDED.confidence),
            times_seen = memory_facts.times_seen + 1,
            last_seen_at = now()
        RETURNING {_FACT_FIELDS}
        """,
        USER_ID, subject, fact, normalize_fact(fact),
        json.dumps(vector), confidence,
    )
    return dict(row)


async def _db_update_fact(
    pool: Any, embed: Any, fact_id: int, fact: str | None,
    subject: str | None, confidence: float | None,
) -> dict | None:
    from assistant.memory.facts import normalize_fact

    current = await pool.fetchrow(
        f"SELECT {_FACT_FIELDS} FROM memory_facts WHERE id = $1 AND user_id = $2",
        fact_id, USER_ID,
    )
    if current is None:
        return None
    new_fact = fact if fact is not None else current["fact"]
    new_subject = subject if subject is not None else current["subject"]
    new_confidence = confidence if confidence is not None else float(current["confidence"])
    vector = await embed.embed_one(new_fact)
    row = await pool.fetchrow(
        f"""
        UPDATE memory_facts
        SET fact = $3, fact_norm = $4, subject = $5, confidence = $6,
            embedding = $7::vector, last_seen_at = now()
        WHERE id = $1 AND user_id = $2
        RETURNING {_FACT_FIELDS}
        """,
        fact_id, USER_ID, new_fact, normalize_fact(new_fact),
        new_subject, new_confidence, json.dumps(vector),
    )
    return dict(row) if row else None


async def _db_delete_fact(pool: Any, fact_id: int) -> bool:
    result = await pool.execute(
        "DELETE FROM memory_facts WHERE id = $1 AND user_id = $2", fact_id, USER_ID,
    )
    return result.endswith(" 1")


async def _db_categories(pool: Any) -> list[dict]:
    rows = await pool.fetch(
        """
        SELECT subject, count(*) AS count
        FROM memory_facts
        WHERE user_id = $1 AND superseded_by IS NULL
        GROUP BY subject ORDER BY count DESC, subject
        """,
        USER_ID,
    )
    return [dict(r) for r in rows]


async def _db_sources(pool: Any) -> list[dict]:
    rows = await pool.fetch(
        """
        SELECT source, count(*) AS count
        FROM memory_facts
        WHERE user_id = $1 AND superseded_by IS NULL
        GROUP BY source ORDER BY count DESC, source
        """,
        USER_ID,
    )
    return [dict(r) for r in rows]


async def _db_profile(pool: Any) -> dict:
    user = await pool.fetchrow(
        "SELECT id, name, locale, autonomy_level, timezone, created_at "
        "FROM users WHERE id = $1",
        USER_ID,
    )
    counts = await pool.fetchrow(
        """
        SELECT
          (SELECT count(*) FROM memory_facts
            WHERE user_id = $1 AND superseded_by IS NULL) AS facts,
          (SELECT count(*) FROM goals
            WHERE user_id = $1 AND status <> 'done') AS goals,
          (SELECT count(*) FROM episodes WHERE user_id = $1) AS episodes
        """,
        USER_ID,
    )
    return {
        "user": dict(user) if user else None,
        "counts": dict(counts) if counts else {},
    }


async def _db_episodes(pool: Any, limit: int) -> list[dict]:
    rows = await pool.fetch(
        """
        SELECT id, summary, kind, importance, happened_at
        FROM episodes WHERE user_id = $1
        ORDER BY happened_at DESC LIMIT $2
        """,
        USER_ID, limit,
    )
    return [dict(r) for r in rows]


async def _db_actions(pool: Any, limit: int, offset: int) -> list[dict]:
    from assistant.db import jsonb

    rows = await pool.fetch(
        """
        SELECT id, goal_id, mode, action_type, params, result, status,
               error, is_proactive, created_at, action_id, correlation_id, request_id,
               (SELECT state FROM action_runs r WHERE r.action_id=actions_log.action_id) AS execution_state
        FROM actions_log WHERE user_id = $1
        ORDER BY created_at DESC LIMIT $2 OFFSET $3
        """,
        USER_ID, limit, offset,
    )
    items = []
    for row in rows:
        item = dict(row)
        item["params"] = jsonb(item.get("params"))
        item["result"] = jsonb(item.get("result"))
        items.append(item)
    return items


async def _db_hitl(pool: Any, status: str) -> list[dict]:
    from assistant.db import jsonb

    rows = await pool.fetch(
        """
        SELECT id, action_type, params, reason, status, created_at, resolved_at,action_id,correlation_id,request_id
        FROM hitl_requests
        WHERE user_id = $1 AND ($2::text IS NULL OR status = $2)
        ORDER BY created_at DESC LIMIT 50
        """,
        USER_ID, status or None,
    )
    items = []
    for row in rows:
        item = dict(row)
        item["params"] = jsonb(item.get("params"))
        items.append(item)
    return items


async def _db_search_history(pool: Any, limit: int) -> list[dict]:
    from assistant.db import jsonb

    rows = await pool.fetch(
        """
        SELECT id, params, result, status, created_at
        FROM actions_log
        WHERE user_id = $1 AND action_type = 'web_search'
        ORDER BY created_at DESC LIMIT $2
        """,
        USER_ID, limit,
    )
    items = []
    for row in rows:
        params = jsonb(row["params"])
        result = jsonb(row["result"])
        items.append({
            "id": row["id"],
            "query": str(params.get("query", "")),
            "status": row["status"],
            "created_at": row["created_at"],
            "results": len((result.get("result") or {}).get("results") or [])
            if isinstance(result, dict) else 0,
        })
    return items


# ---------------------------------------------------------------------------
# Сериализация
# ---------------------------------------------------------------------------

def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class ApiService:
    """Единая точка вызовов backend для HTTP/WS-слоя."""

    def __init__(
        self,
        config: AppConfig,
        assistant: Any,
        events: EventHub,
        realtime: Any = None,
        *,
        token: str = "",
        dev_mode: bool = False,
        on_shutdown: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.assistant = assistant
        self.events = events
        self.realtime = realtime
        self.token = token
        register_secret(token)
        for name in SECRET_FIELDS:
            register_secret(str(getattr(config, name, "") or ""))
        self.dev_mode = dev_mode
        self._on_shutdown = on_shutdown
        self.started_at = time.time()
        runtime = getattr(assistant, "requests", None)
        self.requests = runtime if isinstance(runtime, RequestRuntime) else RequestRuntime()
        if self.events is not None:
            self.requests.observer = self.events.publish
        self._turn_tasks: set[asyncio.Task] = set()
        self._voice_thread: threading.Thread | None = None
        self._voice_lock = threading.Lock()
        self._realtime_lock = asyncio.Lock()
        self._settings_lock = threading.Lock()
        self.approvals = ApprovalManager()

    # -- события ----------------------------------------------------------

    def bind_callbacks(self) -> None:
        """Подключить колбэки Люси к WebSocket-шине."""
        self.assistant.on_status = self.on_status
        self.assistant.on_user_message = self.on_user_message
        self.assistant.on_assistant_message = self.on_assistant_message
        self.assistant.on_error = self.on_error
        self.assistant.set_file_confirmation_callback(self.confirm)
        self.assistant.proactive.notifier = self.on_proactive
        self.assistant.proactive.set_tool_observer(self.on_tool_event)

    def on_status(self, text: str) -> None:
        self.events.publish("chat.status", {"text": text})

    def on_user_message(self, text: str) -> None:
        self.events.publish("chat.user", {"text": text})

    def on_assistant_message(self, text: str) -> None:
        self.events.publish("chat.assistant", {"text": text})
        # Видео-модель в UI сама решает, какой клип включить: логика эмоции
        # остаётся в одном месте — здесь, на стороне backend-а.
        self.events.publish("avatar.emotion", {"emotion": emotion_from_text(text)})

    def on_error(self, text: str) -> None:
        failure = report_error(RuntimeError(text), "assistant_error")
        self.events.publish("chat.error", {"text": failure["detail"], **failure})

    def on_proactive(self, user_id: str, text: str) -> None:
        self.events.publish("proactive.message", {"user_id": user_id, "text": text})

    def on_realtime(self, text: str) -> None:
        self.events.publish("realtime.text", {"text": text})

    def on_tool_event(self, payload: dict) -> None:
        kind = payload.get("kind")
        if kind == "started":
            self.events.publish("tool.started", {
                "action": payload.get("action"),
                "params": payload.get("params"),
                "mode": payload.get("mode"),
            })
        elif kind == "finished":
            self.events.publish("tool.finished", {
                "action": payload.get("action"),
                "ok": payload.get("ok"),
                "result": payload.get("result"),
                "error": payload.get("error"),
                "duration_ms": payload.get("duration_ms"),
            })
        elif kind == "hitl_required":
            self.events.publish("hitl.request", {
                "action": payload.get("action"),
                "reason": payload.get("reason"),
            })

    # -- подтверждения файловых операций ---------------------------------

    def confirm(self, action: str, target: str, preview: str) -> bool:
        with trace_scope(action=True):
            return self._confirm(action, target, preview)

    def _confirm(self, action: str, target: str, preview: str) -> bool:
        """Синхронное подтверждение для FileManager/SystemController.

        Вызывается из рабочего потока ассистента: ждём решение пользователя
        из UI (до 120 с, как старый Qt-диалог).
        """
        check_cancelled()
        snapshot = ActionSnapshot.capture(action, {"target": target, "preview": preview})
        trace = current_trace()
        snapshot = replace(snapshot, trace=trace)
        journal = self.requests.journal
        transition = (lambda identifier, state: journal.approval_transition(
            identifier, trace.action_id, trace.correlation_id, state)) if journal is not None else None
        request_id = self.approvals.create(snapshot, CONFIRM_TIMEOUT_S, transition=transition)
        try:
            self.events.publish("confirm.request", {
                "id": request_id, "action": action,
                "target": target, "preview": preview,
                "expires_at": time.time() + CONFIRM_TIMEOUT_S,
                **{key: value for key, value in trace.payload().items() if key != 'request_id'},
            })
            request = current_request()
            if request is None:
                return self.approvals.wait(request_id, snapshot)
            with request.on_cancel(lambda: self.approvals.discard(request_id)):
                allowed = self.approvals.wait(request_id, snapshot)
                request.check()
                return allowed
        finally:
            try:
                self.approvals.discard(request_id)
            finally:
                self.events.publish("confirm.resolved", {"id": request_id, **{key: value for key, value in trace.payload().items() if key != 'request_id'}})

    def resolve_confirm(self, request_id: str, approved: bool) -> bool:
        trace = self.approvals.identity(request_id)
        if not self.approvals.resolve(request_id, approved):
            return False
        self.events.publish("confirm.resolved", {
            "id": request_id, "approved": bool(approved),
            **(trace.payload() if trace else {}),
        })
        return True

    # -- доступ к проактивному движку ------------------------------------

    @property
    def proactive(self) -> Any:
        return self.assistant.proactive

    def _require_bridge(self) -> Any:
        bridge = self.proactive
        if not bridge.enabled or bridge.assistant_obj is None or bridge.loop is None:
            raise BackendNotReady()
        return bridge

    async def _db(self, func: Callable[[Any], Any], timeout: float = 40.0) -> Any:
        bridge = self._require_bridge()
        future = asyncio.run_coroutine_threadsafe(
            func(bridge.assistant_obj.pool), bridge.loop,
        )
        try:
            return await asyncio.to_thread(future.result, timeout)
        except HTTPException:
            raise
        except Exception as error:  # noqa: BLE001
            logger.warning("Запрос к PostgreSQL не удался: %s", error)
            raise HTTPException(status_code=503, detail=f"PostgreSQL: {error}") from error

    async def _db_with_llm(self, func: Callable[[Any, Any], Any], timeout: float = 120.0) -> Any:
        bridge = self._require_bridge()
        embed = bridge.assistant_obj.orchestrator.main_llm
        future = asyncio.run_coroutine_threadsafe(
            func(bridge.assistant_obj.pool, embed), bridge.loop,
        )
        try:
            return await asyncio.to_thread(future.result, timeout)
        except Exception as error:  # noqa: BLE001
            logger.warning("Запрос к памяти не удался: %s", error)
            raise HTTPException(status_code=503, detail=f"Память: {error}") from error

    # -- чат --------------------------------------------------------------

    async def run_turn(self, text: str, *, request_id: str | None = None) -> dict:
        try:
            request = self.requests.begin(request_id=request_id)
        except RequestBusy:
            raise HTTPException(409, "Ещё обрабатываю предыдущий запрос.") from None
        except RequestAlreadySeen:
            raise HTTPException(409, "Этот запрос уже был принят. Проверьте его состояние.") from None
        return await self._run_request(request, self.assistant.process_text, text)

    async def _run_request(self, request, function, *args, on_done=None) -> dict:
        async def work() -> dict:
            try:
                reply = await asyncio.to_thread(
                    self.requests.execute, request, function, *args,
                )
                return {**request.payload(), "reply": reply if isinstance(reply, str) else ""}
            except RequestCancelled:
                return {**request.payload(), "reply": ""}
            except Exception as error:
                failure = report_error(error, "turn_failed")
                self.events.publish("chat.error", {
                    "text": failure["detail"], **failure, **request.payload(),
                })
                raise HTTPException(status_code=500, detail=PUBLIC_ERROR) from error
            finally:
                if on_done is not None:
                    on_done()

        task = asyncio.create_task(work(), name=f"turn-{request.request_id}")
        self._turn_tasks.add(task)

        def done(finished: asyncio.Task) -> None:
            self._turn_tasks.discard(finished)
            if not finished.cancelled():
                finished.exception()  # Observe failures even if HTTP disconnected.

        task.add_done_callback(done)
        # Losing an HTTP response does not release ownership or retry the command.
        return await asyncio.shield(task)

    def request_state(self, request_id: str) -> dict:
        state = self.requests.snapshot(request_id)
        if state is None:
            raise HTTPException(404, "Запрос не найден.")
        if self.requests.journal is not None:
            state = {**state, 'actions': self.requests.journal.actions(request_id)}
        return state

    def cancel_turn(self, request_id: str) -> dict:
        state = self.requests.cancel(request_id, remember_unknown=True)
        if state is None:
            raise HTTPException(404, "Запрос не найден.")
        return state

    def stop_speech(self) -> None:
        active = self.requests.snapshot()
        try:
            self.assistant.tts.stop()
        finally:
            self.events.publish("voice.state", {
                "state": "idle", **({"request_id": active["request_id"]} if active else {}),
            })

    def rate(self, rating: int) -> dict:
        self.assistant.rate_last_response(int(rating))
        return {"ok": True, "rating": int(rating)}

    def new_dialogue(self) -> dict:
        try:
            with self.requests.exclusive():
                self.assistant.clear_history()
                self.events.publish("chat.cleared", {})
        except RequestBusy:
            raise HTTPException(409, "Сначала завершите или отмените текущий запрос.") from None
        return {"ok": True}

    async def listen_once(self, *, request_id: str | None = None) -> dict:
        if self.requests.snapshot() is not None:
            raise HTTPException(409, "Ещё обрабатываю предыдущий запрос.")
        if not self._voice_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="Микрофон уже слушает")
        handed_off = False
        try:
            async with self._realtime_lock:
                if self.realtime is not None and self.realtime.running:
                    raise HTTPException(status_code=409, detail="Микрофоном управляет realtime-режим")
                try:
                    request = self.requests.begin(source="voice", request_id=request_id)
                except RequestBusy:
                    raise HTTPException(409, "Ещё обрабатываю предыдущий запрос.") from None
                except RequestAlreadySeen:
                    raise HTTPException(409, "Этот запрос уже был принят или отменён.") from None
                self.events.publish("voice.state", {"state": "listening", "request_id": request.request_id})

                def finished() -> None:
                    self._voice_lock.release()
                    self.events.publish("voice.state", {
                        "state": "idle", "request_id": request.request_id,
                        "correlation_id": request.request_id,
                    })

                handed_off = True
                result = await self._run_request(request, self.assistant.listen_once, on_done=finished)
            return {"ok": True, **result}
        finally:
            if not handed_off:
                self._voice_lock.release()

    def history(self, limit: int = 50) -> list[dict]:
        from core.dialogue_memory import load_recent_exchanges, DEFAULT_DIALOGUE_TURNS

        exchanges = load_recent_exchanges(
            Path(self.config.base_dir) / "dialogues",
            limit=max(limit, DEFAULT_DIALOGUE_TURNS),
        )
        items: list[dict] = []
        for user, assistant in exchanges:
            if user:
                items.append({"role": "user", "text": user})
            if assistant:
                items.append({"role": "assistant", "text": assistant})
        return items[-limit:]

    # -- сессии / архив ---------------------------------------------------

    def _dialogues_dir(self) -> Path:
        return Path(self.config.base_dir) / "dialogues"

    def sessions(self) -> list[dict]:
        folder = self._dialogues_dir()
        if not folder.exists():
            return []
        items: list[dict] = []
        for path in sorted(folder.glob("*.jsonl"), reverse=True):
            count = 0
            preview = ""
            last_time = ""
            try:
                with open(path, encoding="utf-8") as file:
                    for line in file:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        count += 1
                        last_time = str(data.get("time", "")) or last_time
                        if not preview:
                            preview = str(data.get("user", "")).strip()[:120]
            except OSError as error:
                logger.warning("Не удалось прочитать %s: %s", path, error)
                continue
            items.append({
                "id": path.stem, "date": path.stem, "messages": count * 2,
                "preview": preview, "last_time": last_time,
                "size": path.stat().st_size,
            })
        return items

    def session_messages(self, session_id: str) -> dict:
        if not session_id.replace("-", "").replace("_", "").isalnum():
            raise HTTPException(status_code=400, detail="некорректный id сессии")
        path = self._dialogues_dir() / f"{session_id}.jsonl"
        if not path.exists():
            raise HTTPException(status_code=404, detail="сессия не найдена")
        messages: list[dict] = []
        with open(path, encoding="utf-8") as file:
            for line in file:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                stamp = data.get("time", "")
                if data.get("user"):
                    messages.append({"role": "user", "text": data["user"], "ts": stamp})
                if data.get("assistant"):
                    messages.append({
                        "role": "assistant", "text": data["assistant"], "ts": stamp,
                    })
        return {"id": session_id, "date": session_id, "messages": messages}

    # -- память -----------------------------------------------------------

    def _json_facts_path(self, scope: str) -> Path:
        folder = JSON_FACT_SCOPES.get(scope)
        if folder is None:
            raise HTTPException(status_code=400, detail="неизвестный источник памяти")
        return Path(self.config.base_dir) / "databases" / folder / "facts.json"

    def _read_json_facts(self, scope: str) -> list[str]:
        path = self._json_facts_path(scope)
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return [str(item) for item in data if str(item).strip()]
        except (OSError, json.JSONDecodeError) as error:
            logger.warning("Не удалось прочитать %s: %s", path, error)
            return []

    def _write_json_facts(self, scope: str, facts: list[str]) -> None:
        path = self._json_facts_path(scope)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _JSON_FACTS_LOCK:
            if path.exists():
                path.with_suffix(".json.bak").write_text(
                    path.read_text(encoding="utf-8"), encoding="utf-8",
                )
            path.write_text(
                json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8",
            )

    def legacy_facts(self, scope: str) -> list[dict]:
        return [
            {"scope": scope, "index": index, "fact": fact}
            for index, fact in enumerate(self._read_json_facts(scope))
        ]

    def add_legacy_fact(self, payload: LegacyFactCreate) -> dict:
        facts = self._read_json_facts(payload.scope)
        if payload.fact.strip() in facts:
            raise HTTPException(status_code=409, detail="такой факт уже сохранён")
        facts.append(payload.fact.strip())
        self._write_json_facts(payload.scope, facts)
        return {"ok": True, "count": len(facts)}

    def update_legacy_fact(self, scope: str, index: int, payload: LegacyFactUpdate) -> dict:
        facts = self._read_json_facts(scope)
        if index < 0 or index >= len(facts):
            raise HTTPException(status_code=404, detail="факт не найден")
        facts[index] = payload.fact.strip()
        self._write_json_facts(scope, facts)
        self.assistant.rag._load()
        return {"ok": True}

    def delete_legacy_fact(self, scope: str, index: int) -> dict:
        facts = self._read_json_facts(scope)
        if index < 0 or index >= len(facts):
            raise HTTPException(status_code=404, detail="факт не найден")
        facts.pop(index)
        self._write_json_facts(scope, facts)
        self.assistant.rag._load()
        return {"ok": True, "count": len(facts)}

    async def facts(
        self, query: str = "", subject: str = "", scope: str = "",
        limit: int = 100, offset: int = 0,
    ) -> dict:
        items: list[dict] = []
        if scope in ("", "postgres"):
            rows = await self._db(
                lambda pool: _db_facts(pool, query or None, subject or None, limit, offset),
            )
            for row in rows:
                row = _jsonable(row)
                row["scope"] = "postgres"
                items.append(row)
        if scope in ("", "legacy_user", "legacy_lucy"):
            for name, source in (("user", "legacy_user"), ("lucy", "legacy_lucy")):
                if scope not in ("", source):
                    continue
                for item in self.legacy_facts(name):
                    if query and query.lower() not in item["fact"].lower():
                        continue
                    item["source"] = source
                    item["id"] = f"{name}:{item['index']}"
                    items.append(item)
        return {"items": items, "total": len(items)}

    async def search_facts(self, query: str, limit: int = 20) -> dict:
        if not query.strip():
            return {"items": []}
        try:
            rows = await self._db_with_llm(
                lambda pool, embed: _db_search_facts(pool, embed, query, limit),
            )
            items = []
            for row in rows:
                row = _jsonable(row)
                row["scope"] = "postgres"
                row["similarity"] = round(float(row.get("similarity") or 0), 4)
                items.append(row)
            return {"items": items, "mode": "semantic"}
        except HTTPException:
            rows = await self._db(
                lambda pool: _db_facts(pool, query, None, limit, 0),
            )
            items = []
            for row in rows:
                row = _jsonable(row)
                row["scope"] = "postgres"
                items.append(row)
            return {"items": items, "mode": "text"}

    async def add_fact(self, payload: FactCreate) -> dict:
        row = await self._db_with_llm(
            lambda pool, embed: _db_add_fact(
                pool, embed, payload.fact, payload.subject, payload.confidence,
            ),
        )
        self.events.publish("memory.changed", {"action": "created"})
        return {"item": _jsonable(dict(row)), "scope": "postgres"}

    async def update_fact(self, fact_id: int, payload: FactUpdate) -> dict:
        row = await self._db_with_llm(
            lambda pool, embed: _db_update_fact(
                pool, embed, fact_id, payload.fact, payload.subject, payload.confidence,
            ),
        )
        if row is None:
            raise HTTPException(status_code=404, detail="факт не найден")
        self.events.publish("memory.changed", {"action": "updated"})
        return {"item": _jsonable(dict(row)), "scope": "postgres"}

    async def delete_fact(self, fact_id: int) -> dict:
        ok = await self._db(lambda pool: _db_delete_fact(pool, fact_id))
        if not ok:
            raise HTTPException(status_code=404, detail="факт не найден")
        self.events.publish("memory.changed", {"action": "deleted"})
        return {"ok": True}

    async def categories(self) -> list[dict]:
        return _jsonable(await self._db(_db_categories))

    async def sources(self) -> dict:
        data = {"postgres": _jsonable(await self._db(_db_sources))}
        data["memory_system"] = _jsonable(self.assistant.memory.stats())
        data["legacy"] = [
            {"source": scope, "count": len(self._read_json_facts(scope))}
            for scope in ("user", "lucy")
        ]
        return data

    async def profile(self) -> dict:
        data = _jsonable(await self._db(_db_profile))
        data["legacy_facts"] = self.legacy_facts("user")
        data["assistant_name"] = "Lyci"
        return data

    def wiki(self, query: str = "", limit: int = 100) -> list[dict]:
        return _jsonable(self.assistant.memory.wiki_facts(query, limit))

    def timeline(self, limit: int = 50) -> list[dict]:
        return _jsonable(self.assistant.memory.timeline(limit))

    async def episodes(self, limit: int = 30) -> list[dict]:
        return _jsonable(await self._db(lambda pool: _db_episodes(pool, limit)))

    # -- настройки --------------------------------------------------------

    def settings_payload(self) -> dict:
        cfg = self.config
        return {
            "model": {
                "llm_provider": cfg.llm_provider,
                "provider_label": llm_provider_label(cfg),
                "model": cfg.model,
                "qwen_base_url": cfg.qwen_base_url,
                "qwen_api_key_set": bool(str(cfg.qwen_api_key).strip()),
                "api_key_set": bool(str(cfg.api_key).strip()),
                "opencode_cli_path": cfg.opencode_cli_path,
                "temperature": cfg.temperature,
                "max_tokens": cfg.max_tokens,
                "timeout": cfg.timeout,
                "verify_ssl": cfg.verify_ssl,
                "fallback_enabled": cfg.fallback_enabled,
                "llama_autostart": cfg.llama_autostart,
                "llama_server_dir": str(cfg.llama_server_dir or ""),
                "llama_model_path": str(cfg.llama_model_path or ""),
                "llama_port": cfg.llama_port,
                "system_prompt": cfg.system_prompt,
            },
            "voice": {
                "tts_engine": cfg.tts_engine,
                "tts_enabled": cfg.tts_enabled,
                "edge_tts_voice": cfg.edge_tts_voice,
                "edge_tts_rate": cfg.edge_tts_rate,
                "tts_volume": cfg.tts_volume,
                "tts_silero_speed": cfg.tts_silero_speed,
                "silero_speaker": cfg.silero_speaker,
                "xtts_reference_wav": str(cfg.xtts_reference_wav or ""),
                "stt_language": cfg.stt_language,
                "stt_listen_timeout": cfg.stt_listen_timeout,
                "stt_phrase_limit": cfg.stt_phrase_limit,
            },
            "search": {
                "web_tools_enabled": cfg.web_tools_enabled,
                "chain": ["bing", "duckduckgo", "duckduckgo-lite", "seznam"],
            },
            "general": {
                "file_tools_enabled": cfg.file_tools_enabled,
                "system_tools_enabled": cfg.system_tools_enabled,
                "scenarios_enabled": cfg.scenarios_enabled,
                "realtime_enabled": cfg.realtime_enabled,
                "realtime_vision_enabled": cfg.realtime_vision_enabled,
                "realtime_ocr_enabled": cfg.realtime_ocr_enabled,
                "realtime_vlm_enabled": cfg.realtime_vlm_enabled,
                "realtime_audio_device": cfg.realtime_audio_device,
            },
            "catalog": {
                "providers": LLM_PROVIDERS,
                "models": {
                    "gigachat": list(DEFAULT_MODELS),
                    "qwen": list(DEFAULT_QWEN_MODELS),
                    "openai_compat": list(DEFAULT_OPENAI_COMPAT_MODELS),
                    "opencode_cli": list(DEFAULT_OPENAI_COMPAT_MODELS),
                },
                "tts_engines": TTS_ENGINES,
                "tts_voices": TTS_VOICES,
                "silero_speakers": SILERO_SPEAKERS,
                "stt_engines": {"Google Web Speech (облако)": "google"},
            },
        }

    def _apply(self, cfg: AppConfig) -> None:
        with self._settings_lock:
            for name in SECRET_FIELDS:
                register_secret(str(getattr(cfg, name, "") or ""))
            cfg.save()
            self.config = cfg
            self.assistant.update_config(cfg)
            self.events.publish("settings.changed", {})

    def _current(self) -> AppConfig:
        return self.config

    def update_model(self, payload: ModelSettings) -> dict:
        data = payload.model_dump(exclude_unset=True)
        secret = data.pop("qwen_api_key", None)
        cfg = replace(self._current(), **data)
        if secret:
            cfg = replace(cfg, qwen_api_key=secret)
        self._apply(cfg)
        return self.settings_payload()["model"]

    def update_voice(self, payload: VoiceSettings) -> dict:
        data = payload.model_dump(exclude_unset=True)
        cfg = replace(self._current(), **data)
        self._apply(cfg)
        return self.settings_payload()["voice"]

    def update_search(self, payload: SearchSettings) -> dict:
        data = payload.model_dump(exclude_unset=True)
        cfg = replace(self._current(), **data)
        self._apply(cfg)
        return self.settings_payload()["search"]

    async def update_general(self, payload: GeneralSettings) -> dict:
        data = payload.model_dump(exclude_unset=True)
        old = self._current()
        cfg = replace(old, **data)
        self._apply(cfg)
        realtime_changed = old.realtime_enabled != cfg.realtime_enabled
        if realtime_changed:
            await self._toggle_realtime(cfg.realtime_enabled)
        return self.settings_payload()["general"]

    async def _toggle_realtime(self, enabled: bool) -> None:
        """Поднять/остановить realtime-режим без перезапуска приложения."""
        async with self._realtime_lock:
            if enabled and self._voice_lock.locked():
                raise HTTPException(409, "Микрофон ещё занят текущим запросом.")
            if enabled and self.realtime is None:
                try:
                    from realtime.service import RealtimeService

                    service = RealtimeService(
                        self.assistant,
                        on_text=self.on_realtime,
                        on_status=self.on_status,
                        on_error=self.on_error,
                        on_exit=lambda: None,
                    )
                    ok = await asyncio.to_thread(service.start)
                    if not ok:
                        await asyncio.to_thread(service.stop)
                        raise HTTPException(
                            status_code=500,
                            detail="Realtime не поднялся (микрофон/VAD). "
                                   "Проверьте устройство и зависимости.",
                        )
                    self.realtime = service
                except HTTPException:
                    cfg = replace(self._current(), realtime_enabled=False)
                    self._apply(cfg)
                    raise
                except Exception as error:  # noqa: BLE001
                    cfg = replace(self._current(), realtime_enabled=False)
                    self._apply(cfg)
                    raise HTTPException(status_code=500, detail=str(error)) from error
            elif not enabled and self.realtime is not None:
                service, self.realtime = self.realtime, None
                await asyncio.to_thread(service.stop)

    async def models(self) -> dict:
        provider = self._current().llm_provider.strip().lower()
        try:
            models = await asyncio.wait_for(
                asyncio.to_thread(self.assistant.llm.fetch_models), timeout=25,
            )
            return {"models": models, "source": "api"}
        except asyncio.TimeoutError:
            return {"models": [], "source": "timeout",
                    "error": "провайдер не ответил за 25 с"}
        except Exception as error:  # noqa: BLE001
            catalog = self.settings_payload()["catalog"]["models"].get(provider, [])
            failure = report_error(error, "models_unavailable")
            return {"models": catalog, "source": "catalog", "error": failure["detail"], **failure}

    async def test_model(self) -> dict:
        started = time.time()
        try:
            models = await asyncio.wait_for(
                asyncio.to_thread(self.assistant.llm.fetch_models), timeout=25,
            )
            return {
                "ok": True, "latency_ms": round((time.time() - started) * 1000),
                "models": len(models or []),
            }
        except Exception as error:  # noqa: BLE001
            failure = report_error(error, "model_test_failed")
            return {"ok": False, "error": failure["detail"], **failure}

    def test_voice(self, text: str) -> dict:
        try:
            request = self.requests.begin(source="voice_test")
        except RequestBusy:
            raise HTTPException(409, "Ещё обрабатываю предыдущий запрос.") from None

        def speak() -> None:
            with request.on_cancel(self.assistant.tts.stop):
                check_cancelled()
                try:
                    self.events.publish("voice.state", {"state": "speaking"})
                    self.assistant.tts.speak(text, should_continue=lambda: not request.cancelled.is_set())
                finally:
                    self.events.publish("voice.state", {"state": "idle"})

        def work() -> None:
            try:
                self.requests.execute(request, speak)
            except RequestCancelled:
                pass
            except Exception as error:
                failure = report_error(error, "voice_failed")
                self.events.publish("chat.error", {"text": failure["detail"], **failure, **request.payload()})

        self._voice_thread = threading.Thread(target=work, name="voice-test", daemon=True)
        self._voice_thread.start()
        return {"ok": True, "request_id": request.request_id}

    # -- веб-поиск --------------------------------------------------------

    def search_status(self) -> dict:
        web = getattr(self.assistant.llm, "web_search", None)
        last = None
        if web is not None:
            try:
                last = web.last_search()
            except Exception:  # noqa: BLE001
                last = None
        return {
            "enabled": bool(self._current().web_tools_enabled),
            "provider": "bing → duckduckgo → seznam",
            "chain": ["bing", "duckduckgo", "duckduckgo-lite", "seznam"],
            "last": last,
        }

    async def run_search(self, query: str, max_results: int) -> dict:
        web = getattr(self.assistant.llm, "web_search", None)
        if web is None:
            raise HTTPException(status_code=400, detail="веб-поиск выключен")
        result = await asyncio.to_thread(web.search, query, max_results=max_results)
        self.events.publish("search.result", {"query": query, "ok": result.get("ok")})
        return result

    async def search_history(self, limit: int = 50) -> list[dict]:
        try:
            return _jsonable(await self._db(lambda pool: _db_search_history(pool, limit)))
        except HTTPException:
            return []

    # -- автоматизация ----------------------------------------------------

    def automation_jobs(self) -> list[dict]:
        bridge = self.proactive
        if not bridge.enabled or bridge.assistant_obj is None:
            return []
        try:
            jobs = bridge.assistant_obj.scheduler.scheduler.get_jobs()
        except Exception as error:  # noqa: BLE001
            logger.warning("Не удалось прочитать задания планировщика: %s", error)
            return []
        items = []
        for job in jobs:
            items.append({
                "id": job.id,
                "name": job.name,
                "next_run": job.next_run_time.isoformat() if job.next_run_time else None,
                "trigger": str(job.trigger),
            })
        return items

    def autonomy(self) -> dict:
        bridge = self.proactive
        if not bridge.enabled or bridge.assistant_obj is None:
            raise HTTPException(status_code=503, detail="проактивный движок недоступен")
        cfg = bridge.assistant_obj.cfg
        return {
            "level": cfg.autonomy_level,
            "daily_budget": cfg.daily_proactive_budget,
            "staleness_days": cfg.staleness_days,
            "risk_action_types": list(cfg.risk_action_types),
        }

    async def set_autonomy(self, payload: AutonomySettings) -> dict:
        try:
            await asyncio.to_thread(
                self.proactive.apply_autonomy, payload.level, payload.daily_budget,
            )
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=str(error)) from error
        self.events.publish("settings.changed", {"autonomy": payload.model_dump()})
        return self.autonomy()

    def fire(self, trigger: str) -> dict:
        allowed = {"morning_check", "weekly_digest", "staleness_scan"}
        if trigger not in allowed:
            raise HTTPException(status_code=400, detail="неизвестный триггер")
        if not self.proactive.enabled:
            raise HTTPException(status_code=503, detail="проактивный движок недоступен")
        self.proactive.fire(trigger)
        self.events.publish("automation.fired", {"trigger": trigger})
        return {"ok": True, "trigger": trigger}

    async def actions(self, limit: int, offset: int) -> list[dict]:
        return _jsonable(await self._db(lambda pool: _db_actions(pool, limit, offset)))

    async def action_trace(self, action_id: str) -> dict:
        local = self.requests.journal.action_trace(action_id) if self.requests.journal is not None else {'actions': [], 'approvals': [], 'events': []}
        remote = None
        try:
            remote = await self._db(lambda pool: ActionAudit(pool).trace(USER_ID, action_id))
        except BackendNotReady:
            if not local['actions'] and not local['approvals']:
                raise
        if remote is None and not local['actions'] and not local['approvals']:
            raise HTTPException(404, 'Действие не найдено')
        return _jsonable({'action': remote, 'local': local})

    async def hitl(self, status: str = "pending") -> list[dict]:
        return _jsonable(await self._db(lambda pool: _db_hitl(pool, status)))

    async def resolve_hitl(self, request_id: int, approved: bool) -> dict:
        try:
            result = await asyncio.to_thread(
                self.proactive.resolve_hitl, request_id, approved,
            )
        except Exception as error:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=str(error)) from error
        if result.get("ok") or result.get("status") == "expired":
            self.events.publish("hitl.resolved", {
                "id": request_id, "approved": result.get("status") == "approved",
                "status": result.get("status"), "result": result,
                **{key: result[key] for key in ('action_id','correlation_id','request_id') if result.get(key)},
            })
        return result

    # -- инструменты / сценарии ------------------------------------------

    def tools(self) -> list[dict]:
        bridge = self.proactive
        if not bridge.enabled or bridge.assistant_obj is None:
            return []
        try:
            schemas = bridge.assistant_obj.orchestrator.tools.schemas()
        except Exception as error:  # noqa: BLE001
            logger.warning("Не удалось прочитать реестр инструментов: %s", error)
            return []
        risky = set(bridge.assistant_obj.cfg.risk_action_types)
        return [
            {**item, "risk": item.get("name") in risky}
            for item in schemas
        ]

    def scenarios(self) -> list[dict]:
        return [item.to_dict() for item in self.assistant.scenarios.list_scenarios()]

    def save_scenario(self, payload: ScenarioPayload) -> dict:
        from core.scenarios import Scenario

        data = payload.model_dump()
        if not data.get("id"):
            data["id"] = uuid.uuid4().hex[:10]
        scenario = Scenario.from_dict(data)
        self.assistant.scenarios.upsert(scenario)
        self.assistant.reload_scenarios()
        self.events.publish("settings.changed", {"scenario": scenario.id})
        return scenario.to_dict()

    def delete_scenario(self, scenario_id: str) -> dict:
        if not self.assistant.scenarios.delete(scenario_id):
            raise HTTPException(status_code=404, detail="сценарий не найден")
        self.assistant.reload_scenarios()
        return {"ok": True}

    # -- здоровье ---------------------------------------------------------

    async def health(self) -> dict:
        cfg = self._current()
        db_ok = False
        db_error = PUBLIC_ERROR if self.proactive.error else ""
        if self.proactive.enabled:
            try:
                await self._db(_db_ping, timeout=5)
                db_ok = True
                db_error = ""
            except HTTPException:
                db_error = PUBLIC_ERROR
        return {
            "ok": True,
            "version": "2.0",
            "assistant": "Lyci",
            "pid": os.getpid(),
            "uptime_s": round(time.time() - self.started_at),
            "llm": {
                "provider": cfg.llm_provider,
                "label": llm_provider_label(cfg),
                "model": cfg.model,
                "temperature": cfg.temperature,
                "key_set": bool(str(cfg.qwen_api_key or cfg.api_key).strip()),
                "fallback": cfg.fallback_enabled,
            },
            "database": {"connected": db_ok, "error": db_error},
            "proactive": {"enabled": self.proactive.enabled,
                          "error": PUBLIC_ERROR if self.proactive.error else ""},
            "realtime": {
                "enabled": bool(cfg.realtime_enabled),
                "running": self.realtime is not None and self.realtime.running,
            },
            "voice": {"tts": cfg.tts_engine, "tts_enabled": cfg.tts_enabled,
                      "stt": "Google Web Speech"},
            "web": {"enabled": cfg.web_tools_enabled},
            "ws_clients": self.events.subscribers,
        }

    async def shutdown(self) -> None:
        active = self.requests.snapshot()
        if active is not None:
            await asyncio.to_thread(self.requests.cancel, active["request_id"])
        await self._toggle_realtime(False)
        await asyncio.to_thread(self.assistant.stop)
        if self._voice_thread is not None:
            await asyncio.to_thread(self._voice_thread.join)
        if self._turn_tasks:
            await asyncio.gather(*self._turn_tasks, return_exceptions=True)

    def request_shutdown(self) -> dict:
        if self._on_shutdown is None:
            raise HTTPException(status_code=503, detail="Остановка недоступна в этом режиме")
        active = self.requests.snapshot()
        if active is not None:
            self.requests.cancel(active["request_id"])
        self._on_shutdown()
        return {"ok": True}
