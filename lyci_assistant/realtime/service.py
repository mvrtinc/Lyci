# ============================================================
# Realtime-сервис: один asyncio-loop в отдельном потоке
# ============================================================
"""Фоновая служба реального времени.

Qt владеет главным потоком, поэтому весь asyncio живёт в отдельном
потоке `realtime-loop`. GUI получает только сигналы через колбэки
(`on_text`, `on_status`, `on_error`), которые вызывающий код оборачивает
в Qt-сигналы.

Задачи запускаются через `asyncio.gather` и перезапускаются супервизором:
падение OCR или микрофона не убивает остальные подсистемы.
"""

from __future__ import annotations

import asyncio
import logging
import threading

from .audio_manager import AudioManager
from .context_manager import ContextManager
from .pipeline import ReplyPipeline
from .vision_manager import GeminiDescriber, VisionManager

logger = logging.getLogger("lucy.realtime")


def _audio_device(raw) -> int | str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return text


class RealtimeService:
    """Владеет микрофоном, зрением и конвейером ответа."""

    def __init__(
        self,
        assistant,
        *,
        on_text=None,
        on_status=None,
        on_error=None,
        on_exit=None,
    ) -> None:
        self.assistant = assistant
        self.config = assistant.config
        self.ctx = ContextManager()
        self._on_text = on_text
        self._on_status = on_status
        self._on_error = on_error
        self._on_exit = on_exit
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop: asyncio.Event | None = None
        self._pipeline: ReplyPipeline | None = None
        self._ready = threading.Event()
        self._start_error = ""

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, timeout: float = 15.0) -> bool:
        if self.running:
            return True
        self._ready.clear()
        self._start_error = ""
        # OODA/память должны быть доступны realtime-пути так же, как
        # обычному: поднимаем их отдельным потоком до первого запроса.
        threading.Thread(
            target=self.assistant.proactive.start,
            name="proactive-start",
            daemon=True,
        ).start()
        self._thread = threading.Thread(
            target=self._run, name="realtime-loop", daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout):
            self._start_error = f"запуск дольше {timeout:.0f} с"
            logger.error("Realtime не поднялся: %s", self._start_error)
            return False
        if self._start_error:
            logger.error("Realtime не поднялся: %s", self._start_error)
            return False
        return True

    def stop(self, timeout: float = 10.0) -> None:
        if self._loop is not None and self._stop is not None:
            try:
                self._loop.call_soon_threadsafe(self._stop.set)
            except RuntimeError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                logger.warning("Realtime-loop не завершился за %.0f с", timeout)

    def pause(self, value: bool = True) -> None:
        """Пауза мониторинга экрана (микрофон и barge-in остаются)."""
        self.ctx.set_paused(value)
        if value:
            # На паузе не держим последний кадр в памяти и в промпте.
            self.ctx.clear()
        logger.info("Мониторинг экрана: %s", "пауза" if value else "работа")

    def toggle_pause(self) -> bool:
        value = not self.ctx.paused
        self.pause(value)
        return value

    def _speak_proactive(self, message: str) -> None:
        """Проактивное сообщение из OODA — озвучить в realtime-loop.

        Если Люси уже говорит, сообщение остаётся в трее и в логе:
        перебивать собственный ответ фоновой репликой нельзя.
        """
        loop = self._loop
        if loop is None or not loop.is_running():
            return

        async def say_if_idle() -> None:
            pipeline = self._pipeline
            if pipeline is None:
                return
            if self.ctx.speaking or pipeline.busy:
                logger.info("Проактивность без озвучки: идёт диалог")
                return
            await pipeline.say(message)

        asyncio.run_coroutine_threadsafe(say_if_idle(), loop)

    # -- внутреннее -------------------------------------------------------
    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop = asyncio.Event()
        try:
            loop.run_until_complete(self._amain())
        except Exception as error:  # noqa: BLE001 — поток не должен падать молча
            self._start_error = str(error)
            logger.exception("Realtime-loop упал")
        finally:
            self._ready.set()  # не заставляем start() ждать полный таймаут
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:  # noqa: BLE001
                pass
            loop.close()
            self._loop = None
            logger.info("Realtime-loop остановлен")

    async def _amain(self) -> None:
        loop = asyncio.get_running_loop()
        stop = self._stop
        assert stop is not None

        describer = None
        if self.config.realtime_vlm_enabled:
            provider = getattr(self.assistant.llm, "vision_provider", None)
            if provider is not None:
                describer = GeminiDescriber(provider)
                logger.info("VLM-описание экрана включено")
            else:
                logger.warning("VLM включён, но OpenAI-совместимый провайдер недоступен")

        pipeline = ReplyPipeline(
            self.ctx,
            self.assistant,
            on_text=self._on_text,
            on_status=self._on_status,
            on_error=self._on_error,
            on_exit=self._on_exit,
        )
        self._pipeline = pipeline
        # Проактивные сообщения OODA озвучиваем через общий конвейер,
        # а не отдельным TTS-потоком (иначе говорят одновременно).
        self.assistant.proactive_speaker = self._speak_proactive
        vision = VisionManager(
            self.ctx,
            idle_interval=self.config.realtime_vision_interval_idle,
            active_interval=self.config.realtime_vision_interval_active,
            ocr_enabled=self.config.realtime_ocr_enabled,
            describer=describer,
        )
        def interrupt_reply() -> None:
            self.assistant.tts.stop()
            loop.call_soon_threadsafe(pipeline.cancel)

        audio = AudioManager(
            self.ctx,
            loop=loop,
            on_utterance=pipeline.handle_utterance,
            stop_tts=interrupt_reply,
            barge_in_ms=self.config.realtime_barge_in_ms,
            end_silence_ms=self.config.realtime_end_silence_ms,
            barge_in_min_rms=self.config.realtime_barge_in_min_rms,
            device=_audio_device(self.config.realtime_audio_device),
        )

        greeting_task: asyncio.Task | None = None
        greeting = (self.config.greeting or "").strip()
        if greeting:
            greeting_task = asyncio.create_task(pipeline.say(greeting))

        vision_enabled = self.config.realtime_vision_enabled
        if not vision_enabled:
            logger.info("Зрение отключено настройкой realtime_vision_enabled")

        tasks = [
            asyncio.create_task(
                self._supervise("audio", lambda: audio.run(stop), stop)
            ),
        ]
        if vision_enabled:
            tasks.append(
                asyncio.create_task(
                    self._supervise("vision", lambda: vision.run(stop), stop)
                )
            )
        try:
            self._ready.set()
            await asyncio.gather(*tasks)
        finally:
            pipeline.cancel()
            await pipeline.wait_closed()
            if greeting_task is not None and not greeting_task.done():
                greeting_task.cancel()
            self.assistant.tts.stop()
            self.assistant.proactive_speaker = None
            self._pipeline = None

    @staticmethod
    async def _supervise(name: str, factory, stop: asyncio.Event) -> None:
        """Перезапуск упавшей задачи с backoff, пока сервис не остановлен."""
        delay = 1.0
        while not stop.is_set():
            try:
                await factory()
                return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Задача realtime «%s» упала", name)
                if stop.is_set():
                    return
                await asyncio.sleep(delay)
                delay = min(delay * 2.0, 30.0)
