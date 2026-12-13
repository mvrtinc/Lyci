# ============================================================
# Оркестратор: STT → RAG → LLM → TTS
# ============================================================

import json
import logging
from pathlib import Path
import re
import threading
from datetime import datetime

from config import (
    AppConfig,
    RATING_BAD_COMMANDS,
    RATING_DEFAULT,
    RATING_GOOD_COMMANDS,
)
from core.dialogue_memory import (
    DEFAULT_DIALOGUE_TURNS,
    format_dialogue_context,
    load_recent_exchanges,
)
from core.file_tools import FileManager
from core.requests import (
    RequestBusy, RequestCancelled, RequestRuntime, check_cancelled, current_request,
)
from core.llm_client import LLMClient
from core.memory_bridge import MemoryBridge
from core.proactive_bridge import ProactiveBridge
from core.rag_system import create_rag
from core.text_cleanup import clean_for_display
from core.scenarios import ScenarioEngine
from core.stt_engine import STTEngine
from core.tts_engine import TTSEngine
from gui.animations import LipSyncController, emotion_from_text

logger = logging.getLogger("lucy.assistant")

# Короткие подтверждения/отказы по HITL-заявке (сравнение без пунктуации)
_HITL_YES = {"да", "ок", "окей", "yes", "y", "подтверждаю", "давай",
             "согласен", "согласна", "выполняй"}
_HITL_NO = {"нет", "no", "n", "отмена", "отменить", "не надо", "не нужно",
            "отклоняю"}

# Заголовок блока живого контекста. Идёт в промпт как фон, а не как тема.
SCREEN_CONTEXT_HEADER = "Контекст рабочего стола (фон, не тема ответа)"


def _hitl_verdict(text: str) -> bool | None:
    """«да»/«нет» по HITL-заявке или None, если это обычная реплика."""
    norm = re.sub(r"[^\w\s]", " ", (text or "").lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    if norm in _HITL_YES:
        return True
    if norm in _HITL_NO:
        return False
    return None


def _hitl_exec_reply(res: dict) -> str:
    """Честный ответ по результату исполненного подтверждённого действия."""
    inner = res.get("result")
    tool = inner.get("result") if isinstance(inner, dict) else None
    if isinstance(tool, dict):
        if tool.get("ok") is False:
            return str(tool.get("message") or "Действие не выполнено.")
        if tool.get("message"):
            return str(tool["message"])
    if isinstance(inner, dict) and inner.get("ok") is False:
        return str(inner.get("error") or "Действие не выполнено.")
    return "Готово."


class LucyAssistant:
    """Голосовой цикл ассистента в фоновом потоке."""

    def __init__(
        self,
        config: AppConfig,
        window=None,
        on_status=None,
        on_user_message=None,
        on_assistant_message=None,
        on_error=None,
        on_confirm_file_write=None,
    ):
        self.config = config
        self.window = window

        self._confirm_file_write = on_confirm_file_write
        file_manager = FileManager(
            config.project_root,
            confirm_callback=on_confirm_file_write,
        )
        self.llm = LLMClient(config, file_manager=file_manager)
        self.rag = create_rag(config)
        self.memory = MemoryBridge()
        self.tts = TTSEngine(config)
        self.stt = STTEngine(config)
        self.scenarios = ScenarioEngine(
            config.scenarios_path,
            system=self.llm.system_controller if config.system_tools_enabled else None,
        )
        if config.scenarios_enabled:
            self.llm.set_scenario_memory(self.scenarios.memory_block())

        # Проактивный движок (OODA, PostgreSQL+pgvector, реестр целей):
        # живёт в своём asyncio-loop отдельным потоком; без БД остаётся
        # выключенным (enabled == False) и Люси работает как раньше.
        # system — системные инструменты ПК для OODA (открыть, создать, …)
        self.proactive = ProactiveBridge(
            database_dsn=config.assistant_database_url,
            notifier=self._on_proactive_message,
            persona=config.system_prompt,
            system=self.llm.system_controller if config.system_tools_enabled else None,
            web=self.llm.web_search if config.web_tools_enabled else None,
            legacy_sources={'memory_dir': getattr(self.memory, 'source_directory', None) or config.base_dir / 'memory_system/data',
                'rag_dir': Path(getattr(self.rag, '_user_path', config.base_dir / 'databases/user_memory/facts.json')).parents[1],
                'chroma_db': config.chroma_db_dir / 'chroma.sqlite3', 'owner_id': 1, 'namespace': 'profile',
                'archive_path': config.base_dir / 'memory_archive.sqlite3'},
        )
        # Realtime-режим подменяет озвучку проактивных сообщений своим
        # обработчиком (см. realtime.service); None — обычный TTS-поток.
        self.proactive_speaker = None
        # HITL-заявка движка, ждущая «да»/«нет» пользователя (id или None)
        self._pending_hitl: int | None = None

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lip_sync = LipSyncController(self._on_mouth_volume)
        # Голос и текст делят один lock, чтобы не гонять два LLM/TTS сразу
        self._process_lock = threading.Lock()
        from core.request_journal import RequestJournal
        self.requests = RequestRuntime(self._process_lock, journal=RequestJournal(
            config.base_dir / 'databases' / 'request_journal.sqlite3'))
        self.proactive.journal = self.requests.journal
        # Отдельный лёгкий lock под _pending_exchange: оценка приходит из GUI-потока,
        # финализация — из голосового цикла; основной lock держал бы GUI дольше озвучки
        self._rating_lock = threading.RLock()

        self.on_status = on_status
        self.on_user_message = on_user_message
        self.on_assistant_message = on_assistant_message
        self.on_error = on_error

        self._pending_exchange: tuple[str, str] | None = None
        self._restore_dialogue_history()

    def clear_history(self) -> None:
        self.llm.clear_history()

    def set_file_confirmation_callback(self, callback) -> None:
        """Колбэк подтверждения записи файлов (из GUI)."""
        self._confirm_file_write = callback
        self.llm.set_confirmation_callback(callback)

    def update_config(self, config: AppConfig) -> None:
        self.config = config
        self.llm.config = config
        self.llm.file_manager.project_root = config.project_root.resolve()
        self.llm.system_controller.aliases_path = config.system_aliases_path
        self.llm.system_controller.reload_aliases()
        self.llm.tool_executor.system = (
            self.llm.system_controller if config.system_tools_enabled else None
        )
        self.llm.update_web_tools()
        self.llm.reset_client()
        self.tts.update_config(config)
        self.stt.config = config
        self.stt.update_config(config)
        self.scenarios.path = config.scenarios_path
        self.scenarios.system = (
            self.llm.system_controller if config.system_tools_enabled else None
        )
        self.scenarios.reload()
        if config.scenarios_enabled:
            self.llm.set_scenario_memory(self.scenarios.memory_block())
        else:
            self.llm.set_scenario_memory("")
        # Персона подхватится при следующем старте движка
        self.proactive.persona = (config.system_prompt or "").strip()
        self.proactive.database_dsn = config.assistant_database_url
        # Системные инструменты читаются мостом при старте движка
        self.proactive.system = (
            self.llm.system_controller if config.system_tools_enabled else None
        )
        # Веб-инструменты OODA обновляются на лету (реестр уже создан)
        self.proactive.web = self.llm.web_search

    def reload_scenarios(self) -> None:
        self.scenarios.reload()
        if self.config.scenarios_enabled:
            self.llm.set_scenario_memory(self.scenarios.memory_block())
        else:
            self.llm.set_scenario_memory("")

    def _emit(self, callback, text: str) -> None:
        if callback:
            callback(text)

    def _on_mouth_volume(self, volume: float) -> None:
        if self.window:
            self.window.mouth_changed.emit(volume)

    def _update_gui_emotion(self, text: str) -> None:
        if self.window:
            self.window.emotion_changed.emit(emotion_from_text(text))

    def _show_text(self, text: str) -> None:
        if self.window:
            self.window.subtitle_changed.emit(text)

    # -- Проактивность ----------------------------------------------------

    def _on_proactive_message(self, _user_id: str, message: str) -> None:
        """Сообщение из OODA-цикла (приходит из asyncio-потока моста).

        Люси сама «заговаривает» без запроса: подпись на экране, уведомление
        в трее и озвучка — но только если её сейчас не просят о чём-то другом.
        """
        logger.info("Проактивное сообщение: %s", message)
        self._emit(self.on_assistant_message, message)
        self._show_text(message)
        if self.window:
            self._update_gui_emotion(message)
            if hasattr(self.window, "tray_notify"):
                # Qt-сигнал: доставка в GUI-поток, трей не потокобезопасен
                self.window.tray_notify.emit(message)
        if self.proactive_speaker is not None:
            # Realtime-режим: озвучкой владеет его asyncio-loop, иначе
            # второй TTS-поток будет говорить поверх ответа.
            try:
                self.proactive_speaker(message)
            except Exception:  # noqa: BLE001 — уведомление уже показано
                logger.exception("Не удалось озвучить проактивное сообщение")
            return
        threading.Thread(
            target=self._speak_proactive, args=(message,),
            name="proactive-tts", daemon=True,
        ).start()

    def _speak_proactive(self, message: str) -> None:
        """Озвучить фоновое сообщение, уступив активному диалогу."""
        if self._stop_event.is_set():
            return
        if not self._process_lock.acquire(blocking=False):
            logger.info("Проактивность без озвучки: идёт обработка запроса")
            return
        try:
            self._emit(self.on_status, "Говорю...")
            self.tts.speak(message, on_volume=self._lip_sync.process_volume)
        except Exception as error:  # noqa: BLE001 — озвучка не критична
            logger.warning("Проактивное сообщение без озвучки: %s", error)
        finally:
            self._lip_sync.reset()
            self._process_lock.release()
            self._emit(self.on_status, "Готов")

    def _ask_via_ooda(
        self, user_text: str, context: str, *, screen_context: str = "",
    ) -> str | None:
        """Ответ через OODA-цикл (память, цели, guardrails, инструменты).

        `None` — движок недоступен или не сформулировал ответ: вызывающий
        код идёт привычным путём (llm.ask + RAG), поведение не меняется.
        """
        if not self.proactive.enabled:
            return None
        # «да»/«нет» — это решение по HITL-заявке, а не новая реплика
        if self._pending_hitl is not None:
            request_id, self._pending_hitl = self._pending_hitl, None
            verdict = _hitl_verdict(user_text)
            if verdict is not None:
                return self._resolve_hitl(request_id, verdict)
            # пользователь ответил не по делу — заявка снимается
        try:
            result = self.proactive.handle(
                user_text, context=context, screen_context=screen_context,
            )
            check_cancelled()
        except RequestCancelled:
            raise
        except Exception as error:  # noqa: BLE001
            check_cancelled()
            logger.warning("OODA недоступен, работаю по обычному пути: %s", error)
            return None
        if result is None:
            return None
        logger.info(
            "OODA: mode=%s action=%s понимание=%s",
            result.mode, result.action_type or "-", result.understanding or "-",
        )
        if result.blocked_reason:
            logger.info("OODA: действие остановлено: %s", result.blocked_reason)
        # Заявка на разрешение: следующее «да»/«нет» пользователя — решение по ней
        hitl_id = (result.action_result or {}).get("hitl_request_id")
        self._pending_hitl = int(hitl_id) if hitl_id else None
        reply = (result.reply or "").strip()
        if not reply:
            return None  # тихое действие без реплики — пускай отвечает llm.ask
        return reply

    def _resolve_hitl(self, request_id: int, approved: bool) -> str:
        """Применить «да»/«нет» пользователя к HITL-заявке движка."""
        try:
            res = self.proactive.resolve_hitl(request_id, approved)
            check_cancelled()
        except RequestCancelled:
            raise
        except Exception as error:  # noqa: BLE001
            check_cancelled()
            logger.warning("Не удалось применить разрешение: %s", error)
            return "Не получилось обработать разрешение, попробуй ещё раз."
        if not res.get("ok"):
            return str(res.get("error") or "Заявка уже обработана.")
        if not approved:
            return "Хорошо, отменила."
        return _hitl_exec_reply(res)

    def _restore_dialogue_history(self) -> None:
        dialogues_dir = self.config.base_dir / "dialogues"
        exchanges = load_recent_exchanges(dialogues_dir, limit=DEFAULT_DIALOGUE_TURNS)
        if exchanges:
            self.llm.restore_history(exchanges)
            logger.info("Восстановлено реплик диалога: %d", len(exchanges))

    def _recent_dialogue_context(self) -> str:
        recent = self.llm.format_recent_history(limit=DEFAULT_DIALOGUE_TURNS)
        if recent:
            return recent
        dialogues_dir = self.config.base_dir / "dialogues"
        return format_dialogue_context(
            load_recent_exchanges(dialogues_dir, limit=DEFAULT_DIALOGUE_TURNS)
        )

    def _save_dialogue(self, user_text: str, answer: str) -> None:
        path = self.config.base_dir / "dialogues" / f"{datetime.now():%Y-%m-%d}.jsonl"
        entry = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "user": user_text,
            "assistant": answer,
        }
        try:
            with open(path, "a", encoding="utf-8") as file:
                file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as error:
            logger.warning("Не удалось сохранить диалог: %s", error)

    def _set_pending_exchange(self, question: str, answer: str) -> None:
        with self._rating_lock:
            self._pending_exchange = (question, answer)
        if self.window and hasattr(self.window, "rating_prompt_changed"):
            self.window.rating_prompt_changed.emit(True)

    def _clear_pending_exchange(self) -> None:
        with self._rating_lock:
            self._pending_exchange = None
        if self.window and hasattr(self.window, "rating_prompt_changed"):
            self.window.rating_prompt_changed.emit(False)

    def _commit_pending_experience(self, rating: int) -> None:
        # caller держит _rating_lock
        if not self._pending_exchange:
            return
        question, answer = self._pending_exchange
        if hasattr(self.rag, "add_experience"):
            self.rag.add_experience(question, answer, rating=rating)
        self._clear_pending_exchange()

    def _finalize_pending_with_default(self) -> None:
        with self._rating_lock:
            if self._pending_exchange:
                self._commit_pending_experience(RATING_DEFAULT)

    def rate_last_response(self, rating: int) -> None:
        """Оценка последнего ответа (из GUI или голосом)."""
        with self._rating_lock:
            if not self._pending_exchange:
                self._emit(self.on_assistant_message, "Нечего оценивать.")
                return
            self._commit_pending_experience(rating)
        msg = "Записала, ответ зашёл в опыт." if rating >= 4 else "Поняла, этот ответ в опыт не пойдёт."
        self._emit(self.on_assistant_message, msg)
        self._show_text(msg)

    def _try_handle_rating_command(self, user_text: str) -> bool:
        lower = user_text.lower().strip()
        with self._rating_lock:
            if not self._pending_exchange:
                return False
        if any(cmd in lower for cmd in RATING_GOOD_COMMANDS):
            self.rate_last_response(5)
            return True
        if any(cmd in lower for cmd in RATING_BAD_COMMANDS):
            self.rate_last_response(2)
            return True
        return False

    @staticmethod
    def _error_reply(error: Exception) -> str:
        """Человекочитаемый ответ на ошибку вместо универсального «Сбой сети»."""
        text = str(error).strip()
        if "не ответил за" in text:
            return "Задача выполняется слишком долго. Повтори запрос через минуту."
        # Провайдер уже отдал русское сообщение (дневной лимит и т.п.)
        if text and any("а" <= c.lower() <= "я" for c in text[:60]):
            return text[:250]
        return "Сбой сети. Повтори ещё раз."

    def handle_text_input(self, text: str) -> str:
        """Текстовый ввод из GUI — параллельно с голосовым циклом."""
        user_text = (text or "").strip()
        if not user_text:
            return ""
        try:
            return self.process_text(user_text)
        except RequestBusy:
            return "Ещё обрабатываю предыдущий запрос."
        except RequestCancelled:
            return ""
        except Exception as error:
            msg = self._error_reply(error)
            logger.error("Ошибка текстового ввода: %s", error)
            self._emit(self.on_error, str(error))
            self._emit(self.on_assistant_message, msg)
            self._show_text(msg)
            return msg

    def process_text(self, user_text: str, *, source: str = "chat") -> str:
        """Обработать текстовый ввод (голос, GUI, тесты)."""
        if self.requests.owns(current_request()):
            return self._process_text(user_text)
        request = self.requests.begin(source=source)
        return self.requests.execute(request, self._process_text, user_text)

    def _process_text(self, user_text: str) -> str:
        request = current_request()
        with request.on_cancel(self.tts.stop):
            check_cancelled()
            self.tts.stop()
            self._finalize_pending_with_default()
            check_cancelled()
            self._emit(self.on_user_message, user_text)
            self._emit(self.on_status, "Думаю...")
            if self.window:
                self.window.emotion_changed.emit("thinking")

            answer = self.generate_reply(user_text)
            check_cancelled()

            self._emit(self.on_assistant_message, answer)
            self._update_gui_emotion(answer)
            self._show_text(answer)

            self._commit_turn(user_text, answer)

            check_cancelled()
            self._emit(self.on_status, "Говорю...")
            try:
                self.tts.speak(answer, on_volume=self._lip_sync.process_volume,
                               should_continue=lambda: not request.cancelled.is_set())
            except RequestCancelled:
                raise
            except Exception as error:
                check_cancelled()
                logger.error("TTS недоступен: %s", error)
                self._emit(self.on_error, f"Озвучка недоступна: {error}")
            finally:
                self._lip_sync.reset()

            check_cancelled()
            self._emit(self.on_status, "Готов")
            return answer

    def generate_reply(self, user_text: str, *, screen_context: str = "") -> str:
        """Только текст ответа: без lock, TTS, GUI-сигналов и записи в память.

        Realtime-режим вызывает этот метод напрямую, чтобы успеть озвучить
        ответ асинхронно и не держать `_process_lock` на всё время синтеза.
        """
        check_cancelled()
        answer = None
        if self.config.scenarios_enabled:
            answer = self.scenarios.try_run(user_text)

        if answer is None:
            check_cancelled()
            def legacy_context():
                memory_context = self.memory.query_context(user_text) if self.memory.available else ''
                return self.rag.build_context(user_text, recent_dialogue=self._recent_dialogue_context(), extra_context=memory_context)

            engine = getattr(self.proactive, 'assistant_obj', None)
            canonical = self.proactive.enabled and getattr(getattr(engine, 'cfg', None), 'memory_read_mode', 'legacy') != 'legacy'
            context = '' if canonical else legacy_context()
            check_cancelled()
            # Сначала OODA-цикл (память PostgreSQL, цели, проактивность);
            # при недоступности движка — привычный путь llm.ask + RAG
            answer = self._ask_via_ooda(
                user_text, context, screen_context=screen_context,
            )
            if answer is None:
                check_cancelled()
                if canonical:
                    context = legacy_context()
                plain_context = context
                if screen_context:
                    plain_context = (
                        f"{context}\n\n{SCREEN_CONTEXT_HEADER}:\n{screen_context}"
                    )
                answer = self.llm.ask(user_text, context=plain_context)
                check_cancelled()
                # Ответ сформирован вне OODA: без записи окно диалога
                # движка о нём не знает и анти-цикл-защита не сработает
                self.proactive.remember("assistant", answer)
            else:
                # история чата должна знать об ответе, полученном не через ask
                self.llm.append_exchange(user_text, answer)

        check_cancelled()
        return clean_for_display(answer)

    def _commit_turn(self, user_text: str, answer: str) -> None:
        """Побочные эффекты хода: факты, память, диалог и оценка ответа."""
        check_cancelled()
        self._save_dialogue(user_text, answer)
        check_cancelled()
        accepted = self.proactive.commit_memory(user_text, answer)
        if not accepted:
            saved_facts = self.rag.extract_and_save_facts(
                user_text, answer, self.llm.extract_facts,
            )
            check_cancelled()
            if self.memory.available:
                self.memory.ingest(user_text, answer, facts=saved_facts)
        check_cancelled()
        self._set_pending_exchange(user_text, answer)

    def process_speech_volume(self, volume: float) -> None:
        """Колбэк липсинка для realtime-озвучки (публичная обёртка)."""
        self._lip_sync.process_volume(volume)

    def listen_once(self) -> None:
        if self.requests.owns(current_request()):
            return self._listen_once()
        request = self.requests.begin(source="voice")
        return self.requests.execute(request, self._listen_once)

    def _listen_once(self) -> None:
        self._emit(self.on_status, "Слушаю...")
        try:
            user_text = self.stt.listen()
            check_cancelled()
        except RequestCancelled:
            raise
        except Exception as error:
            check_cancelled()
            self._emit(self.on_error, str(error))
            self._emit(self.on_status, "Ошибка микрофона")
            return

        if not user_text:
            self._emit(self.on_status, "Ожидание...")
            return

        if user_text.lower().strip() in self.config.exit_commands:
            self._finalize_pending_with_default()
            goodbye = "Ладно, выхожу. Пока!"
            self._emit(self.on_assistant_message, goodbye)
            self._show_text(goodbye)
            try:
                self.tts.speak(goodbye, on_volume=self._lip_sync.process_volume)
            except Exception as error:
                logger.warning("Прощание без озвучки: %s", error)
            self.stop()
            return

        if self._try_handle_rating_command(user_text):
            self._emit(self.on_status, "Готов")
            return

        try:
            self.process_text(user_text, source="voice")
        except (RequestBusy, RequestCancelled):
            return
        except Exception as error:
            msg = self._error_reply(error)
            logger.error("Ошибка обработки: %s", error)
            self._emit(self.on_error, str(error))
            self._emit(self.on_assistant_message, msg)
            self._show_text(msg)
            try:
                self.tts.speak(msg, on_volume=self._lip_sync.process_volume)
            except Exception:
                pass

    def _run_loop(self) -> None:
        greeting = self.config.greeting
        self._emit(self.on_assistant_message, greeting)
        self._show_text(greeting)
        self._update_gui_emotion("happy")

        try:
            self.tts.speak(greeting, on_volume=self._lip_sync.process_volume)
        except Exception as error:
            logger.warning("Приветствие без озвучки: %s", error)

        self._emit(self.on_status, "Готов")

        while not self._stop_event.is_set():
            try:
                self.listen_once()
            except (RequestBusy, RequestCancelled):
                self._stop_event.wait(0.1)
            except Exception as error:
                # Голосовой цикл не должен умирать ни при какой ошибке
                logger.exception("Ошибка голосового цикла: %s", error)
                self._emit(self.on_error, f"Внутренняя ошибка: {error}")
                self._stop_event.wait(2.0)

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        # Проактивный движок поднимаем отдельным потоком: открытие пула БД
        # не должно откладывать приветствие; пока не готов — Люси отвечает
        # обычным путём (см. _ask_via_ooda)
        threading.Thread(
            target=self.proactive.start, name="proactive-start", daemon=True,
        ).start()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        active = self.requests.snapshot()
        if active is not None:
            self.requests.cancel(active["request_id"])
        self.tts.stop()
        self.proactive.stop()

    def wait(self, timeout: float = 1.0) -> None:
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
