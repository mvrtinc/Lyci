# ============================================================
# Мост «Люси» ↔ proactive_assistant (asyncio в отдельном потоке)
# ============================================================
"""Проактивный движок (OODA, PostgreSQL+pgvector, APScheduler) живёт на asyncio.

У Люси глобального asyncio НЕТ — только Qt event loop и daemon-потоки
(см. tts_engine.speak: свой цикл на каждый вызов). Поэтому мост поднимает
СВОЙ event loop в отдельном daemon-потоке и ходит туда через
`asyncio.run_coroutine_threadsafe`, а события из движка возвращает через
готовый колбэк `notifier` (паттерн ConfirmBridge из main.py).

Модуль обязаны работать и без PostgreSQL: любая ошибка запуска превращается
в `enabled == False`, и Люси продолжает отвечать обычным путём (llm.ask + RAG).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import sys
import threading
from core.requests import RequestCancelled, action_context, check_cancelled, current_request
from assistant.action_trace import ActionUncertain
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("lucy.proactive")

_ROOT = Path(__file__).resolve().parents[2]           # корень репозитория
_PA_SRC = _ROOT / "proactive_assistant" / "src"
_START_TIMEOUT_S = 60.0   # открытие пула + регистрация задач планировщика
_HANDLE_TIMEOUT_S = 360.0  # Includes bounded task execution and verification.

# (user_id, message) — приходит из asyncio-потока движка
ProactiveNotifier = Callable[[str, str], None]


class ProactiveBridge:
    """Жизненный цикл и вызовы proactive_assistant из кода Люси."""

    def __init__(self, notifier: ProactiveNotifier | None = None,
                 persona: str = "", system: Any = None, web: Any = None,
                 database_dsn: str = "", legacy_sources: dict | None = None) -> None:
        self._notifier = notifier
        self.persona = persona.strip()   # персона Люси, дописывается в промпты при старте
        self.system = system             # SystemController Люси (или None) — системные инструменты OODA
        self.web = web                   # WebSearch Люси (или None) — поиск/чтение страниц в OODA
        self.database_dsn = database_dsn
        self.legacy_sources = dict(legacy_sources) if legacy_sources else None
        self._lifecycle_lock = threading.Lock()
        self._stop_requested = threading.Event()
        self._assistant: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_error = ""

    # -- состояние --------------------------------------------------------

    def _check_execution(self) -> None:
        check_cancelled()
        if self._stop_requested.is_set():
            raise RequestCancelled()

    @property
    def enabled(self) -> bool:
        """Готов ли движок принимать реплики (БД доступна, старт прошёл)."""
        return self._ready.is_set() and self._assistant is not None

    @property
    def error(self) -> str:
        """Причина отключения (пустая строка, если всё работает)."""
        return self._start_error

    # -- жизненный цикл ---------------------------------------------------

    def start(self, timeout: float = _START_TIMEOUT_S) -> bool:
        """Поднять фоновый поток с OODA-циклом и планировщиком.

        Никогда не бросает исключений: недоступность PostgreSQL/LLM —
        это `False`, а не падение приложения.
        """
        with self._lifecycle_lock:
            if not self._thread or not self._thread.is_alive():
                self._ready.clear()
                self._start_error = ""
                self._assistant = None
                self._stop_requested.clear()
                self._thread = threading.Thread(
                    target=self._run, name="proactive-bridge", daemon=True,
                )
                self._thread.start()
        if not self._ready.wait(timeout):
            self._start_error = f"запуск дольше {timeout:.0f} с"
            logger.warning("Проактивный движок не поднялся: %s", self._start_error)
            return False
        if not self.enabled:
            logger.warning("Проактивный движок отключён: %s", self._start_error)
        return self.enabled

    def handle(self, text: str, *, user_id: int = 1, context: str = "",
               screen_context: str = "",
               timeout: float = _HANDLE_TIMEOUT_S) -> Any:
        """Отправить реплику пользователя через OODA-цикл.

        `screen_context` — короткое описание текущего экрана (realtime-режим).
        Передаётся отдельно от `context`: RAG-история не должна смешиваться
        с живым фоном рабочего стола.

        Возвращает `OODAResult` либо `None`, если движок недоступен/упал —
        тогда вызывающий код работает по обычному пути.
        """
        if not self.enabled or self._loop is None:
            return None
        future = asyncio.run_coroutine_threadsafe(
            self._assistant.handle(
                text, user_id=user_id, context=context,
                screen_context=screen_context,
            ),
            self._loop,
        )
        try:
            return future.result(timeout)
        except RequestCancelled:
            raise
        except ActionUncertain:
            request = current_request()
            if request is not None:
                request.cancel('action_unknown')
                raise RequestCancelled() from None
            raise
        except concurrent.futures.TimeoutError:
            request = current_request()
            if request is not None:
                request.cancel("timeout")
                # Do not abandon an OS tool thread and start a fallback model.
                try:
                    future.result()
                except Exception:
                    pass
                raise RequestCancelled() from None
            future.cancel()
            logger.warning("OODA-цикл не уложился за %.0f с", timeout)
            return None
        except Exception as error:  # noqa: BLE001 — Люси обязана жить без БД
            logger.warning("OODA-цикл недоступен: %s", error)
            return None

    def fire(self, trigger: str) -> None:
        """Немедленно запустить проактивный триггер (staleness/утро/дайджест)."""
        if not self.enabled or self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self._assistant.fire(trigger), self._loop)

    def resolve_hitl(self, request_id: int, approved: bool, *,
                     user_id: int = 1, timeout: float = 60.0) -> dict:
        """Применить решение пользователя («да»/«нет») к HITL-заявке движка.

        Исполнение подтверждённого действия может показать GUI-подтверждение
        SystemController — поэтому таймаут больше обычного.
        """
        if not self.enabled or self._loop is None:
            return {"ok": False, "error": "проактивный движок недоступен"}
        future = asyncio.run_coroutine_threadsafe(
            self._assistant.resolve_hitl(request_id, approved, user_id=user_id),
            self._loop,
        )
        try:
            return future.result(timeout)
        except RequestCancelled:
            raise
        except concurrent.futures.TimeoutError:
            request = current_request()
            if request is not None:
                request.cancel("timeout")
                try:
                    future.result()
                except Exception:
                    pass
                raise RequestCancelled() from None
            future.cancel()
            return {"ok": False, "error": "решение по заявке не уложилось в таймаут"}
        except Exception as error:  # noqa: BLE001
            logger.warning("Решение по HITL-заявке не применилось: %s", error)
            return {"ok": False, "error": str(error)}

    def commit_memory(self, user_text: str, reply: str, *, user_id: int = 1) -> bool:
        """Accept the completed exchange once; False permits the legacy path.

        Registration runs on the bridge loop with the request context, so its
        background task remains owned by the active request until drained.
        An uncertain registration is raised, never retried via another writer.
        """
        if not self.enabled or self._loop is None:
            return False
        engine = self._assistant.orchestrator
        if engine.cfg.memory_write_mode != 'unified':
            return False
        self._check_execution()
        request = current_request()
        turn_id = request.request_id if request is not None else None

        async def register():
            self._check_execution()
            from assistant.ooda.orchestrator import Observation
            engine._spawn_memory_jobs(Observation(user_id, user_text), reply, turn_id=turn_id)
            return True

        future = asyncio.run_coroutine_threadsafe(register(), self._loop)
        return future.result()

    def remember(self, role: str, text: str, *, user_id: int = 1) -> None:
        """Дописать реплику в окно диалога OODA (например, ответ llm.ask).

        Анти-цикл-защита сравнивает новый ответ с предыдущими: без этой
        записи ответы резервного пути для неё не существовали.

        `orchestrator.remember` — синхронный метод, поэтому его нельзя
        отдавать в `run_coroutine_threadsafe` (тот требует корутину):
        планируем вызов в потоке event loop через `call_soon_threadsafe`.
        """
        if not self.enabled or self._loop is None or not str(text).strip():
            return
        try:
            self._loop.call_soon_threadsafe(
                self._assistant.orchestrator.remember, user_id, role, str(text),
            )
        except RuntimeError:
            pass  # loop уже остановлен — запись в окно не критична

    @property
    def assistant_obj(self) -> Any:
        """Готовый `Assistant` проактивного движка (None, пока не поднялся)."""
        return self._assistant

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        """Event loop движка: для запросов к PostgreSQL из API."""
        return self._loop

    def set_tool_observer(self, observer: Callable[[dict], None]) -> None:
        """Подключить наблюдателя инструментов (события в UI).

        Движок стартует в фоне, поэтому установка повторяется в отдельном
        потоке: не блокируем запуск HTTP-сервера ожиданием БД.
        """
        def install() -> None:
            if not self._ready.wait(_START_TIMEOUT_S):
                logger.debug("Наблюдатель инструментов не установлен: движок не готов")
                return
            loop, assistant = self._loop, self._assistant
            if loop is None or assistant is None:
                return
            try:
                loop.call_soon_threadsafe(
                    lambda: setattr(assistant.orchestrator.tools, "observer", observer),
                )
            except RuntimeError:
                pass

        threading.Thread(target=install, name="proactive-observer", daemon=True).start()

    def apply_autonomy(self, level: int, daily_budget: int, timeout: float = 20.0) -> None:
        """Применить уровень автономии и дневной бюджет без перезапуска Люси.

        Меняется только значение уровня: сами правила HITL и риск-список
        остаются прежними (см. security.requires_hitl). Значения
        сохраняются в settings.yaml, чтобы пережить перезапуск.
        """
        if not self.enabled or self._loop is None:
            raise RuntimeError("проактивный движок недоступен")
        future = asyncio.run_coroutine_threadsafe(
            self._apply_autonomy(level, daily_budget), self._loop,
        )
        future.result(timeout)

    async def _apply_autonomy(self, level: int, daily_budget: int) -> None:
        from dataclasses import replace as dataclass_replace

        assistant = self._assistant
        if assistant is None:
            raise RuntimeError("проактивный движок недоступен")
        cfg = dataclass_replace(
            assistant.cfg,
            autonomy_level=int(level),
            daily_proactive_budget=int(daily_budget),
        )
        assistant.cfg = cfg
        assistant.orchestrator.cfg = cfg
        assistant.scheduler.cfg = cfg
        await assistant.pool.execute(
            "UPDATE users SET autonomy_level = $1 WHERE id = $2", int(level), 1,
        )
        self._persist_autonomy(int(level), int(daily_budget))

    def _persist_autonomy(self, level: int, daily_budget: int) -> None:
        """Записать autonomy в settings.yaml (с резервной копией)."""
        import yaml

        from assistant.config import CONFIG_PATH

        path = CONFIG_PATH
        if not path.exists():
            return
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            autonomy = raw.setdefault("autonomy", {})
            autonomy["level"] = level
            autonomy["daily_proactive_budget"] = daily_budget
            path.with_suffix(".yaml.bak").write_text(
                path.read_text(encoding="utf-8"), encoding="utf-8",
            )
            path.write_text(
                yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            logger.info(
                "Автономия обновлена: L%s, бюджет %s/день", level, daily_budget,
            )
        except Exception as error:  # noqa: BLE001 — настройка уже применена
            logger.warning("Не удалось сохранить автономию в settings.yaml: %s", error)

    def stop(self, timeout: float = 15.0) -> None:
        """Корректно закрыть пул PostgreSQL, планировщик и поток loop'а."""
        self._stop_requested.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout)
            if self._thread.is_alive():
                logger.warning("Проактивный движок ещё завершает запуск или остановку")

    # -- внутреннее -------------------------------------------------------

    async def _wait_for_stop(self) -> None:
        while not self._stop_requested.is_set():
            await asyncio.sleep(0.1)

    async def _drain_tasks(self) -> None:
        """Дождаться фоновых задач (память), снять не успевшие — без warnings."""
        tools = getattr(getattr(self._assistant, 'orchestrator', None), 'tools', None)
        if tools is not None and hasattr(tools, 'drain'):
            # Do not cancel the shielded to_thread task itself: its OS worker
            # cannot be cancelled and still owns the pending side effect.
            await tools.drain()
        legacy = getattr(getattr(self._assistant, 'orchestrator', None), 'legacy_memory', None)
        if legacy is not None and hasattr(legacy, 'drain'):
            await legacy.drain()
        current = asyncio.current_task()
        tasks = [
            task for task in asyncio.all_tasks()
            if task is not current and not task.done()
        ]
        if not tasks:
            return
        _done, pending = await asyncio.wait(tasks, timeout=3)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _setup_assistant_logging(self) -> None:
        """Направить логи proactive-движка в журнал Люси.

        У логгеров `assistant.*` в проде НЕТ обработчиков: их
        `logging_setup.setup_logging()` вызывается только в standalone-точке
        входа (assistant/main.py), а мост — нет. Без этой подключки
        WARNING/ERROR утекают в консоль сырым трейсбеком (резервный
        обработчик Python), а INFO теряются вовсе — и стек из фонового
        движка оказывается в консоли, но не в lucy.log.
        """
        lucy_logger = logging.getLogger("lucy")
        if not lucy_logger.handlers:
            return  # логи ещё не настроены (запуск не через main)
        target = logging.getLogger("assistant")
        if target.handlers:
            return  # уже подключены (повторный start)
        target.setLevel(lucy_logger.level)
        for handler in lucy_logger.handlers:
            target.addHandler(handler)     # тот же файл + консоль в формате Люси
        target.propagate = False           # без дублей через root

    def _run(self) -> None:
        """Тело потока: свой event loop + сборка ассистента."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            if str(_PA_SRC) not in sys.path:
                sys.path.insert(0, str(_PA_SRC))
            self._setup_assistant_logging()

            from assistant.app import create_assistant
            from assistant.config import load_config

            cfg = self._inject_persona(load_config())
            if self.database_dsn:
                cfg = replace(cfg, database_dsn=self.database_dsn)
            self._assistant = loop.run_until_complete(
                create_assistant(
                    cfg=cfg, notifier=self._notify, start_scheduler=False,
                ),
            )
            if self.legacy_sources:
                from assistant.memory.legacy import LegacyMemoryAdapter
                sources = dict(self.legacy_sources)
                sources['archive_namespaces'] = cfg.memory_archive_namespaces
                archive_path = sources.get('archive_path')
                if archive_path and Path(archive_path).is_file() and cfg.embedding.provider == 'local':
                    from assistant.llm.local_embedding import LocalEmbedding
                    from assistant.memory.archive import model_identity
                    local_path = LocalEmbedding(cfg.embedding)._local_snapshot()
                    if local_path:
                        try:
                            sources['embedding_identity'] = model_identity(local_path, cfg.embedding.model, cfg.embedding.dimensions)
                        except (OSError, ValueError):
                            logger.warning("Не удалось подтвердить модель архива; доступен поиск по словам")
                self._assistant.orchestrator.legacy_memory = LegacyMemoryAdapter(**sources)
            self._register_system_tools()
            async def start_scheduler():
                self._assistant.scheduler.start()
            loop.run_until_complete(start_scheduler())
            logger.info(
                "Проактивный движок запущен: PostgreSQL, OODA-цикл, планировщик "
                "(автономия L%s, бюджет %s/день)",
                cfg.autonomy_level, cfg.daily_proactive_budget,
            )
            self._ready.set()
            loop.run_until_complete(self._wait_for_stop())
        except Exception as error:  # noqa: BLE001 — Люси обязана жить без БД
            self._start_error = str(error)
            logger.warning("Проактивный движок отключён: %s", error)
        finally:
            self._ready.set()  # чтобы start() не ждал таймаут при ошибке
            if self._assistant is not None:
                try:
                    self._assistant.scheduler.stop()
                    loop.run_until_complete(self._drain_tasks())
                    loop.run_until_complete(self._assistant.shutdown())
                except Exception:
                    logger.exception("Не удалось полностью закрыть проактивный движок")
                self._assistant = None
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:  # noqa: BLE001
                pass
            loop.close()
            self._loop = None

    async def _notify(self, user_id: str, message: str) -> None:
        """Колбэк проактивности: уведомление → Люси (текст + голос + трей)."""
        if not self._notifier or not message:
            return
        try:
            self._notifier(str(user_id), str(message))
        except Exception:  # noqa: BLE001 — ошибка вывода не должна ронять цикл
            logger.exception("Не удалось вывести проактивное сообщение")

    def _register_system_tools(self) -> None:
        """Подключить системные инструменты и веб-поиск Люси к реестру OODA.

        OODA не знает о SystemController/WebSearch (это сторона
        lyci_assistant), поэтому инструменты регистрирует мост. Обёртки
        вызывают синхронные методы через asyncio.to_thread: GUI-подтверждение
        необратимой операции блокирует до 120 с и не должен держать
        event loop планировщика.
        """
        controller = self.system
        web = self.web
        if self._assistant is not None:
            self._assistant.orchestrator.memory_committed_by_host = True
            self._assistant.orchestrator.tools.before_execute = self._check_execution
            self._assistant.orchestrator.tools.execution_context = lambda action: action_context(
                action, journal=getattr(self, 'journal', None))
            self._assistant.orchestrator.memory_should_continue = lambda: (
                not self._stop_requested.is_set() and (current_request() is None or not current_request().cancelled.is_set()))

            def track_memory_job(task) -> None:
                request = current_request()
                if request is not None:
                    async def wait_for_job():
                        await task
                    request.track(asyncio.run_coroutine_threadsafe(wait_for_job(), asyncio.get_running_loop()))

            self._assistant.orchestrator.memory_job_observer = track_memory_job
        if (controller is None and web is None) or self._assistant is None:
            logger.info("Инструменты OODA не подключены (system_tools/web_tools выключены)")
            return
        from assistant.tools.registry import ToolSpec

        registry = self._assistant.orchestrator.tools
        desktop = str(Path.home() / "Desktop")

        def spec(name: str, description: str, properties: dict, required: list[str], call: Any) -> Any:
            async def run(p: dict) -> Any:
                check_cancelled()
                task = asyncio.create_task(asyncio.to_thread(call, p))
                try:
                    return await asyncio.shield(task)
                except asyncio.CancelledError:
                    await task
                    raise
            return ToolSpec(
                name=name, description=description,
                parameters={"type": "object", "required": required,
                            "properties": properties},
                fn=run,
            )

        specs: list[Any] = []
        if controller is not None:
            specs.extend([
                spec("open_url",
                     "Открыть сайт или URL в Chrome (fallback — браузер по умолчанию). "
                     "Используй сохранённую ссылку из последнего поиска.",
                     {"url": {"type": "string"}}, ["url"],
                     lambda p: controller.open_url(str(p.get("url", "")))),
                spec("launch_app",
                     "Запустить приложение по имени или пути (напр. калькулятор, chrome, notepad).",
                     {"target": {"type": "string"}}, ["target"],
                     lambda p: controller.launch_app(str(p.get("target", "")))),
                spec("open_path",
                     f"Открыть папку или файл в проводнике (полный путь; рабочий стол: {desktop}).",
                     {"path": {"type": "string"}}, ["path"],
                     lambda p: controller.open_path(str(p.get("path", "")))),
                spec("list_dir",
                     f"Показать содержимое папки (полный путь; рабочий стол: {desktop}).",
                     {"path": {"type": "string"}}, ["path"],
                     lambda p: controller.list_dir(str(p.get("path", "")))),
                spec("create_dir",
                     f"Создать папку по полному пути (напр. {desktop}\\новости).",
                     {"path": {"type": "string"}}, ["path"],
                     lambda p: controller.create_dir(str(p.get("path", "")))),
                spec("create_file",
                     f"Создать текстовый файл с содержимым (полный путь; рабочий стол: {desktop}). "
                     "Существующий файл не перезаписывается.",
                     {"path": {"type": "string"}, "content": {"type": "string"}},
                     ["path", "content"],
                     lambda p: controller.create_file(str(p.get("path", "")),
                                                      str(p.get("content", "")))),
                spec('read_file', 'Прочитать текстовый UTF-8 файл и получить sha256 перед изменением.',
                     {'path': {'type': 'string'}}, ['path'], lambda p: controller.read_file(p['path'])),
                spec('write_file', 'Записать полный текст файла. Для существующего файла сначала read_file, передать expected_sha256. Перезапись требует подтверждения и сохраняет backup.',
                     {'path': {'type': 'string'}, 'content': {'type': 'string'}, 'expected_sha256': {'type': 'string'}},
                     ['path', 'content'], lambda p: controller.write_file(p['path'], p['content'], p.get('expected_sha256', ''))),
                spec('verify_file', 'Проверить файл с диска: UTF-8, SHA256; HTML-структуру, подробность и анимации.',
                     {'path': {'type': 'string'}, 'detailed': {'type': 'boolean'}, 'animated': {'type': 'boolean'}}, ['path'],
                     lambda p: controller.verify_file(p['path'], p.get('detailed', False), p.get('animated', False))),
                spec('search_files', 'Найти файл по части имени в Desktop, Documents, Downloads и OneDrive; возвращает границы и полноту поиска. query — только имя/часть имени, без слов «открой/найди».',
                     {'query': {'type': 'string'}, 'root': {'type': 'string'}}, ['query'],
                     lambda p: controller.search_files(p['query'], p.get('root', ''))),
                spec('find_apps', 'Найти установленные Windows-приложения по имени, включая приложения Microsoft Store.',
                     {'query': {'type': 'string'}}, ['query'], lambda p: controller.find_apps(p['query'])),
                spec('assistant_info', 'Проверенные технические сведения о текущем ассистенте для документации; без секретов.',
                     {}, [], lambda p: {'ok': True, 'name': 'Lyci', 'version': '2.0.0',
                         'configured_primary_model': self._assistant.cfg.llm_main.model,
                         'active_fallback_model_verified': False,
                         'architecture': ['Windows Tauri + React/Zustand', 'Python FastAPI + WebSocket',
                             'OODA + проверяемое последовательное выполнение инструментов',
                             'Диалог: ShortTermMemory и JSONL', 'Эпизоды: PostgreSQL + pgvector',
                             'Важные факты: PostgreSQL memory_facts', 'Отмена: кооперативная, с ожиданием нативных потоков',
                             'Аудит действий: PostgreSQL, запросов: SQLite', 'TTS: Silero/XTTS/Edge',
                             'STT/VAD: локальные компоненты; конкретный выбор — в настройках'],
                         'limitations': ['Задачи выполняются только пока жив текущий запрос; после выхода выполнение не продолжается',
                             'HTML проверяется структурно; визуальная красота не доказана автоматической проверкой',
                             'Модель может ошибаться, сложные факты требуют источников',
                             'Старые graph/wiki/Chroma ещё не полностью перенесены']}),
                spec("move_path",
                     "Переместить файл или папку (подтверждение обязательно).",
                     {"source": {"type": "string"}, "destination": {"type": "string"}},
                     ["source", "destination"],
                     lambda p: controller.move_path(str(p.get("source", "")),
                                                    str(p.get("destination", "")))),
                spec("copy_path",
                     "Скопировать файл или папку (перезапись цели — с подтверждением).",
                     {"source": {"type": "string"}, "destination": {"type": "string"}},
                     ["source", "destination"],
                     lambda p: controller.copy_path(str(p.get("source", "")),
                                                    str(p.get("destination", "")))),
                spec("delete_path",
                     "Удалить файл или папку (всегда с подтверждением пользователя).",
                     {"path": {"type": "string"}}, ["path"],
                     lambda p: controller.delete_path(str(p.get("path", "")))),
            ])
        if web is not None:
            specs.extend([
                spec("web_search",
                     "Найти в интернете свежие данные: погода, курсы, новости, цены, факты. "
                     "Возвращает заголовки, ссылки и сниппеты.",
                     {"query": {"type": "string"}}, ["query"],
                     lambda p: web.search(str(p.get("query", "")), max_results=4)),
                spec("fetch_page",
                     "Прочитать текст веб-страницы по http(s)-ссылке из результатов web_search.",
                     {"url": {"type": "string"}}, ["url"],
                     lambda p: web.fetch_page(str(p.get("url", "")), max_chars=2500)),
            ])
        registered = 0
        for item in specs:
            try:
                registry.register(item)
                registered += 1
            except ValueError:
                pass  # уже зарегистрировано (повторный старт)
        logger.info("Инструменты OODA подключены: %d", registered)

    def _inject_persona(self, cfg: Any) -> Any:
        """Заставить движок говорить от лица Люси.

        Промпты лежат в settings.yaml и заменяемы без правки кода — персональность
        дописывается поверх них при загрузке, конфиг YAML не трогаем.
        """
        if not self.persona:
            return cfg
        note = (
            "\n\nГовори от лица ассистента «Люси», по-русски, кратко и по делу.\n"
            f"Персональность и правила:\n{self.persona[:2000]}\n"
        )
        prompts = dict(cfg.prompts)
        # «respond» — единый промпт OODA; старые имена оставлены на случай
        # конфигов, написанных до слияния orientation+decision в один вызов.
        for name in ("respond", "decision", "orientation"):
            if name in prompts:
                prompts[name] = prompts[name] + note
        return replace(cfg, prompts=prompts)
