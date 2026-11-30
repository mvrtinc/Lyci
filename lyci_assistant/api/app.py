"""FastAPI-приложение: HTTP-команды и WebSocket-события для Desktop UI.

Слой намеренно тонкий: каждый маршрут — один вызов `ApiService`, где живёт
вся работа с существующим backend Люси. Никакой бизнес-логики здесь нет.

Авторизация: одноразовый токен, который `server.py` создаёт при старте и
кладёт в `%LOCALAPPDATA%\\Lyci\\runtime.json`. Токен передаётся заголовком
`X-Lyci-Token` (HTTP) или query-параметром `?token=` (WebSocket, т.к.
браузерный WebSocket не умеет произвольные заголовки). В dev-режиме
(`LYCI_DEV=1`) запросы с Origin `http://localhost:1420` пропускаются без
токена — это единственный способ работать с Vite dev-сервером.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

import anyio
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .errors import BackendNotReady, report_error

from .schemas import (
    AutonomySettings,
    FactCreate,
    FactUpdate,
    GeneralSettings,
    HitlDecision,
    LegacyFactCreate,
    LegacyFactUpdate,
    ListenRequest,
    ModelSettings,
    RatingRequest,
    ScenarioPayload,
    SearchQuery,
    SearchSettings,
    TurnRequest,
    VoiceSettings,
    VoiceTestRequest,
)
from .service import ApiService

logger = logging.getLogger("lucy.api.app")

DEV_ORIGINS = {
    "http://localhost:1420",
    "http://127.0.0.1:1420",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
}


def _origin_allowed(origin: str, dev_mode: bool) -> bool:
    return bool(dev_mode) and origin.rstrip("/") in DEV_ORIGINS


def _token_matches(expected: str, provided: str | None) -> bool:
    if not expected:
        return False
    if not provided:
        return False
    # Сравнение постоянного времени: токен короткий, но привычка полезная.
    import hmac

    return hmac.compare_digest(expected, provided)


def create_app(
    service: ApiService,
    *,
    ui_dist: Path | None = None,
    lifespan: Any = None,
) -> FastAPI:
    app = FastAPI(
        title="Lyci API", version="2.0",
        docs_url=None, redoc_url=None, lifespan=lifespan,
    )
    app.state.service = service

    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(DEV_ORIGINS),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # -- авторизация ------------------------------------------------------

    async def require_token(request: Request) -> None:
        if _token_matches(service.token, request.headers.get("x-lyci-token")):
            return
        origin = request.headers.get("origin", "")
        if _origin_allowed(origin, service.dev_mode):
            return
        # Локальные запросы без Origin (curl, sidecar health-check) тоже
        # требуют токен: иначе любой процесс на машине получил бы API.
        raise HTTPException(status_code=401, detail="требуется токен Lyci")

    def ws_authorized(websocket: WebSocket) -> bool:
        token = websocket.query_params.get("token")
        if _token_matches(service.token, token):
            return True
        if _token_matches(service.token, websocket.headers.get("x-lyci-token")):
            return True
        origin = websocket.headers.get("origin", "")
        return _origin_allowed(origin, service.dev_mode)

    # -- служебное --------------------------------------------------------

    @app.get("/api/health")
    async def health() -> dict:
        return await service.health()

    @app.get("/api/runtime", dependencies=[Depends(require_token)])
    async def runtime() -> dict:
        """Метаданные рантайма для UI (без секретов)."""
        return {
            "assistant": "Lyci",
            "version": "2.0",
            "dev_mode": service.dev_mode,
            "ws_path": "/ws",
        }

    @app.get("/api/state", dependencies=[Depends(require_token)])
    async def state() -> dict:
        return service.events.snapshot()

    @app.post("/api/shutdown", dependencies=[Depends(require_token)])
    async def request_shutdown() -> dict:
        return service.request_shutdown()

    # -- чат --------------------------------------------------------------

    @app.post("/api/chat/turn", dependencies=[Depends(require_token)])
    async def chat_turn(payload: TurnRequest) -> dict:
        if payload.request_id is not None:
            return await service.run_turn(payload.text, request_id=str(payload.request_id))
        return await service.run_turn(payload.text)

    @app.get("/api/chat/requests/{request_id}", dependencies=[Depends(require_token)])
    async def request_state(request_id: UUID) -> dict:
        return service.request_state(str(request_id))

    @app.post("/api/chat/requests/{request_id}/cancel", dependencies=[Depends(require_token)])
    async def cancel_turn(request_id: UUID) -> dict:
        return await asyncio.to_thread(service.cancel_turn, str(request_id))

    @app.get("/api/chat/history", dependencies=[Depends(require_token)])
    async def chat_history(limit: int = Query(default=50, ge=1, le=500)) -> dict:
        return {"items": service.history(limit)}

    @app.post("/api/chat/new", dependencies=[Depends(require_token)])
    async def chat_new() -> dict:
        return service.new_dialogue()

    @app.post("/api/chat/rate", dependencies=[Depends(require_token)])
    async def chat_rate(payload: RatingRequest) -> dict:
        return service.rate(payload.rating)

    @app.post("/api/mic/listen", dependencies=[Depends(require_token)])
    async def mic_listen(payload: ListenRequest | None = None) -> dict:
        if payload is not None and payload.request_id is not None:
            return await service.listen_once(request_id=str(payload.request_id))
        return await service.listen_once()

    # -- сессии / архив ---------------------------------------------------

    @app.get("/api/sessions", dependencies=[Depends(require_token)])
    async def sessions() -> dict:
        return {"items": service.sessions()}

    @app.get("/api/sessions/{session_id}", dependencies=[Depends(require_token)])
    async def session_messages(session_id: str) -> dict:
        return service.session_messages(session_id)

    # -- настройки --------------------------------------------------------

    @app.get("/api/settings", dependencies=[Depends(require_token)])
    async def settings() -> dict:
        return service.settings_payload()

    @app.put("/api/settings/model", dependencies=[Depends(require_token)])
    async def settings_model(payload: ModelSettings) -> dict:
        return service.update_model(payload)

    @app.put("/api/settings/voice", dependencies=[Depends(require_token)])
    async def settings_voice(payload: VoiceSettings) -> dict:
        return service.update_voice(payload)

    @app.put("/api/settings/search", dependencies=[Depends(require_token)])
    async def settings_search(payload: SearchSettings) -> dict:
        return service.update_search(payload)

    @app.put("/api/settings/general", dependencies=[Depends(require_token)])
    async def settings_general(payload: GeneralSettings) -> dict:
        return await service.update_general(payload)

    @app.get("/api/models", dependencies=[Depends(require_token)])
    async def models() -> dict:
        return await service.models()

    @app.post("/api/models/test", dependencies=[Depends(require_token)])
    async def models_test() -> dict:
        return await service.test_model()

    @app.post("/api/voice/test", dependencies=[Depends(require_token)])
    async def voice_test(payload: VoiceTestRequest | None = None) -> dict:
        text = payload.text if payload else "Привет! Это тест голоса Lyci."
        return service.test_voice(text)

    @app.post("/api/voice/stop", dependencies=[Depends(require_token)])
    async def voice_stop() -> dict:
        await asyncio.to_thread(service.stop_speech)
        return {"ok": True}

    # -- память -----------------------------------------------------------

    @app.get("/api/memory/facts", dependencies=[Depends(require_token)])
    async def memory_facts(
        query: str = "", subject: str = "", scope: str = "",
        limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
    ) -> dict:
        return await service.facts(query, subject, scope, limit, offset)

    @app.get("/api/memory/search", dependencies=[Depends(require_token)])
    async def memory_search(
        query: str = Query(min_length=1), limit: int = Query(default=20, ge=1, le=100),
    ) -> dict:
        return await service.search_facts(query, limit)

    @app.post("/api/memory/facts", dependencies=[Depends(require_token)])
    async def memory_add_fact(payload: FactCreate) -> dict:
        return await service.add_fact(payload)

    @app.patch("/api/memory/facts/{fact_id}", dependencies=[Depends(require_token)])
    async def memory_update_fact(fact_id: int, payload: FactUpdate) -> dict:
        return await service.update_fact(fact_id, payload)

    @app.delete("/api/memory/facts/{fact_id}", dependencies=[Depends(require_token)])
    async def memory_delete_fact(fact_id: int) -> dict:
        return await service.delete_fact(fact_id)

    @app.get("/api/memory/categories", dependencies=[Depends(require_token)])
    async def memory_categories() -> dict:
        return {"items": await service.categories()}

    @app.get("/api/memory/sources", dependencies=[Depends(require_token)])
    async def memory_sources() -> dict:
        return await service.sources()

    @app.get("/api/memory/profile", dependencies=[Depends(require_token)])
    async def memory_profile() -> dict:
        return await service.profile()

    @app.get("/api/memory/wiki", dependencies=[Depends(require_token)])
    async def memory_wiki(
        query: str = "", limit: int = Query(default=100, ge=1, le=500),
    ) -> dict:
        return {"items": service.wiki(query, limit)}

    @app.get("/api/memory/timeline", dependencies=[Depends(require_token)])
    async def memory_timeline(limit: int = Query(default=50, ge=1, le=200)) -> dict:
        return {"items": service.timeline(limit)}

    @app.get("/api/memory/episodes", dependencies=[Depends(require_token)])
    async def memory_episodes(limit: int = Query(default=30, ge=1, le=200)) -> dict:
        return {"items": await service.episodes(limit)}

    @app.get("/api/memory/legacy/{scope}", dependencies=[Depends(require_token)])
    async def legacy_facts(scope: str) -> dict:
        return {"items": service.legacy_facts(scope)}

    @app.post("/api/memory/legacy", dependencies=[Depends(require_token)])
    async def legacy_add(payload: LegacyFactCreate) -> dict:
        return service.add_legacy_fact(payload)

    @app.put("/api/memory/legacy/{scope}/{index}", dependencies=[Depends(require_token)])
    async def legacy_update(scope: str, index: int, payload: LegacyFactUpdate) -> dict:
        return service.update_legacy_fact(scope, index, payload)

    @app.delete("/api/memory/legacy/{scope}/{index}", dependencies=[Depends(require_token)])
    async def legacy_delete(scope: str, index: int) -> dict:
        return service.delete_legacy_fact(scope, index)

    # -- веб-поиск --------------------------------------------------------

    @app.get("/api/search/status", dependencies=[Depends(require_token)])
    async def search_status() -> dict:
        return service.search_status()

    @app.post("/api/search/query", dependencies=[Depends(require_token)])
    async def search_query(payload: SearchQuery) -> dict:
        return await service.run_search(payload.query, payload.max_results)

    @app.get("/api/search/history", dependencies=[Depends(require_token)])
    async def search_history(limit: int = Query(default=50, ge=1, le=200)) -> dict:
        return {"items": await service.search_history(limit)}

    # -- автоматизация ----------------------------------------------------

    @app.get("/api/automation/jobs", dependencies=[Depends(require_token)])
    async def automation_jobs() -> dict:
        return {"items": service.automation_jobs()}

    @app.get("/api/automation/autonomy", dependencies=[Depends(require_token)])
    async def automation_autonomy() -> dict:
        return service.autonomy()

    @app.put("/api/automation/autonomy", dependencies=[Depends(require_token)])
    async def automation_set_autonomy(payload: AutonomySettings) -> dict:
        return await service.set_autonomy(payload)

    @app.post("/api/automation/fire/{trigger}", dependencies=[Depends(require_token)])
    async def automation_fire(trigger: str) -> dict:
        return service.fire(trigger)

    @app.get("/api/automation/actions", dependencies=[Depends(require_token)])
    async def automation_actions(
        limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
    ) -> dict:
        return {"items": await service.actions(limit, offset)}

    @app.get("/api/automation/actions/{action_id}/trace", dependencies=[Depends(require_token)])
    async def action_trace(action_id: UUID) -> dict:
        return await service.action_trace(str(action_id))

    @app.get("/api/automation/hitl", dependencies=[Depends(require_token)])
    async def automation_hitl(status: str = "") -> dict:
        return {"items": await service.hitl(status)}

    @app.post("/api/automation/hitl/{request_id}", dependencies=[Depends(require_token)])
    async def automation_hitl_resolve(request_id: int, payload: HitlDecision) -> dict:
        return await service.resolve_hitl(request_id, payload.approved)

    # -- инструменты / сценарии -------------------------------------------

    @app.get("/api/tools", dependencies=[Depends(require_token)])
    async def tools() -> dict:
        return {"items": service.tools()}

    @app.get("/api/scenarios", dependencies=[Depends(require_token)])
    async def scenarios() -> dict:
        return {"items": service.scenarios()}

    @app.post("/api/scenarios", dependencies=[Depends(require_token)])
    async def scenarios_save(payload: ScenarioPayload) -> dict:
        return service.save_scenario(payload)

    @app.delete("/api/scenarios/{scenario_id}", dependencies=[Depends(require_token)])
    async def scenarios_delete(scenario_id: str) -> dict:
        return service.delete_scenario(scenario_id)

    # -- подтверждения файловых операций ----------------------------------

    @app.post("/api/confirm/{request_id}", dependencies=[Depends(require_token)])
    async def confirm(request_id: str, payload: HitlDecision) -> dict:
        ok = service.resolve_confirm(request_id, payload.approved)
        if not ok:
            raise HTTPException(status_code=404, detail="запрос уже неактуален")
        return {"ok": True}

    # -- WebSocket --------------------------------------------------------

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        if not ws_authorized(websocket):
            await websocket.close(code=4401)
            return
        after_raw = websocket.query_params.get("after")
        session_id = websocket.query_params.get("session_id")
        try:
            after = None if after_raw is None else int(after_raw)
            if after is not None and (after < 0 or not session_id):
                raise ValueError
        except ValueError:
            await websocket.close(code=4400)
            return
        await websocket.accept()
        await websocket.send_json({
            "type": "hello",
            "data": {"assistant": "Lyci", "version": "2.0",
                     "session_id": service.events.session_id},
        })
        subscription = service.events.subscribe(after=after, session_id=session_id)

        async def send_events() -> None:
            async for event in subscription:
                await websocket.send_json(event)

        async def wait_for_disconnect() -> None:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    return

        # An idle event stream must still consume disconnects. Otherwise both
        # closed browser tabs and uvicorn shutdown leave a task waiting on Queue.get().
        tasks = [asyncio.create_task(send_events()), asyncio.create_task(wait_for_disconnect())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                await task
        except WebSocketDisconnect:
            pass
        except Exception as error:  # noqa: BLE001
            logger.debug("WebSocket закрыт: %s", error)
        finally:
            # ASGI may cancel the request while an idle subscription is closing.
            # Finish releasing its tasks/queue even under a cancelled scope.
            with anyio.CancelScope(shield=True):
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await subscription.aclose()

    # -- статика собранного UI (production) -------------------------------

    if ui_dist is not None and (ui_dist / "index.html").exists():
        import json as _json

        assets = ui_dist / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

        # Токен вшивается в index.html: страница отдаётся с того же origin,
        # и UI отправляет его заголовком. Без этого same-origin fetch не
        # отличить от запроса любого локального процесса.
        # index.html читается на каждый запрос: пересборка UI подхватывается
        # без перезапуска backend-а (хеши ассетов меняются).
        def render_index() -> str:
            raw_index = (ui_dist / "index.html").read_text(encoding="utf-8")
            token_script = (
                "<script>window.__LYCI_TOKEN__="
                f"{_json.dumps(service.token)};</script>"
            )
            return raw_index.replace("</head>", f"{token_script}</head>")

        @app.get("/", include_in_schema=False)
        async def index() -> HTMLResponse:
            return HTMLResponse(render_index())

        @app.get("/{path:path}", include_in_schema=False)
        async def spa_fallback(path: str) -> Any:
            # API/WS уже обработаны выше; всё остальное — SPA-маршруты.
            candidate = (ui_dist / path).resolve()
            if candidate.is_file() and ui_dist.resolve() in candidate.parents:
                return FileResponse(candidate)
            return HTMLResponse(render_index())

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        if isinstance(error, BackendNotReady):
            return JSONResponse(status_code=503,
                                content={"detail": error.detail, "code": "backend_not_ready"},
                                headers=error.headers)
        if error.status_code >= 500:
            return JSONResponse(
                status_code=error.status_code, content=report_error(error),
                headers=error.headers,
            )
        return JSONResponse(
            status_code=error.status_code, content={"detail": error.detail},
            headers=error.headers,
        )

    @app.exception_handler(Exception)
    async def unhandled(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse(status_code=500, content=report_error(error))

    return app
