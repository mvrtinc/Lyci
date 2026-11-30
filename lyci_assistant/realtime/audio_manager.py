# ============================================================
# Микрофон: Silero VAD, endpointing и barge-in
# ============================================================
"""Слушатель микрофона с мгновенным прерыванием озвучки.

Схема потоков:
- PortAudio-колбэк только копирует кадр в очередь (никакой логики);
- отдельный `vad-worker` считает вероятность речи и собирает фразу;
- в asyncio-loop уходят готовые события: `barge_in` и `utterance`.

Barge-in считается по устойчивой речи (по умолчанию 3 кадра × 32 мс),
а не по одному кадру: это отсекает щелчки и короткое эхо TTS.
При срабатывании: epoch++, `tts.stop()` (pygame stop ≤ 20 мс),
а текущая фраза продолжает писаться — пользователю не нужно повторять.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import queue
import threading
import time

import numpy as np

from .context_manager import ContextManager

logger = logging.getLogger("lucy.audio")

SAMPLE_RATE = 16000
FRAME_MS = 32
FRAME = SAMPLE_RATE * FRAME_MS // 1000  # 512 сэмплов


class AudioManager:
    """Потоковый VAD-слушатель. Речь пользователя не теряется при barge-in."""

    def __init__(
        self,
        ctx: ContextManager,
        *,
        loop: asyncio.AbstractEventLoop,
        on_utterance,
        on_barge_in=None,
        stop_tts=None,
        speech_threshold: float = 0.55,
        barge_in_ms: int = 96,
        end_silence_ms: int = 600,
        min_speech_ms: int = 200,
        max_utterance_ms: int = 20000,
        pre_roll_ms: int = 300,
        barge_in_min_rms: float = 0.012,
        echo_guard_ms: int = 150,
        device=None,
    ) -> None:
        self.ctx = ctx
        self.loop = loop
        self.on_utterance = on_utterance
        self.on_barge_in = on_barge_in or (lambda: None)
        self.stop_tts = stop_tts or (lambda: None)
        self.speech_threshold = float(speech_threshold)
        self.barge_in_frames = max(1, int(barge_in_ms) // FRAME_MS)
        self.end_silence_frames = max(1, int(end_silence_ms) // FRAME_MS)
        self.min_speech_frames = max(1, int(min_speech_ms) // FRAME_MS)
        self.max_frames = max(1, int(max_utterance_ms) // FRAME_MS)
        self.pre_roll = collections.deque(
            maxlen=max(1, int(pre_roll_ms) // FRAME_MS)
        )
        self.barge_in_min_rms = float(barge_in_min_rms)
        self.echo_guard_ms = max(0, int(echo_guard_ms))
        self.device = device

        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=64)
        self._stop = threading.Event()
        self._vad = None
        self._vad_failed = False

    # -- публичный запуск -------------------------------------------------
    async def run(self, stop: asyncio.Event) -> None:
        try:
            import sounddevice as sd
        except ImportError:
            logger.warning(
                "Микрофон realtime недоступен: не установлен sounddevice. "
                "Установи: pip install -r requirements.txt"
            )
            await stop.wait()
            return

        self._stop.clear()
        worker = threading.Thread(
            target=self._vad_loop, name="vad-worker", daemon=True,
        )
        worker.start()
        try:
            stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=FRAME,
                device=self.device,
                callback=self._on_audio,
            )
        except Exception as error:  # noqa: BLE001 — нет микрофона/занят
            logger.error("Не удалось открыть микрофон: %s", error)
            self._stop.set()
            worker.join(timeout=2.0)
            await stop.wait()
            return
        logger.info("VAD запущен: %.0f мс до barge-in", self.barge_in_frames * FRAME_MS)
        try:
            with stream:
                await stop.wait()
        finally:
            self._stop.set()
            worker.join(timeout=2.0)
            logger.info("VAD остановлен")

    def _on_audio(self, indata, frames, time_info, status) -> None:
        """Нативный колбэк: только копия. Никаких блокировок и логики."""
        if status:
            logger.debug("audio status: %s", status)
        try:
            self._queue.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass  # лучше потерять кадр, чем получить xrun

    # -- VAD --------------------------------------------------------------
    def _load_vad(self):
        if self._vad is None and not self._vad_failed:
            try:
                from silero_vad import load_silero_vad

                self._vad = load_silero_vad(onnx=True)
                logger.info("Silero VAD загружен (ONNX)")
            except Exception as error:  # noqa: BLE001 — деградируем до энергии
                self._vad_failed = True
                logger.warning(
                    "Silero VAD недоступен (%s), использую энергетический детектор",
                    error,
                )
        return self._vad

    def _is_speech(self, frame: np.ndarray, rms: float) -> bool:
        model = self._load_vad()
        if model is None:
            return rms >= self.barge_in_min_rms * 2.0
        import torch

        with torch.no_grad():
            probability = float(model(torch.from_numpy(frame), SAMPLE_RATE).item())
        return probability >= self.speech_threshold and rms >= self.barge_in_min_rms

    def _vad_loop(self) -> None:
        speech_run = 0
        silence_run = 0
        utterance: list[np.ndarray] = []
        collecting = False
        barge_fired = False
        frames_in_utterance = 0
        was_speaking = False
        echo_ready_at = 0.0

        while not self._stop.is_set():
            try:
                frame = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

            rms = float(np.sqrt(np.mean(frame ** 2)))
            speech = self._is_speech(frame, rms)

            # Новый ответ Люси: короткая пауза для детектора, чтобы эхо
            # самого первого слога не считалось перебиванием.
            speaking_now = self.ctx.speaking
            if speaking_now and not was_speaking:
                echo_ready_at = time.monotonic() + self.echo_guard_ms / 1000.0
            was_speaking = speaking_now

            if speech:
                speech_run += 1
                silence_run = 0
            else:
                silence_run += 1
                speech_run = 0

            # 1) barge-in: только пока Люси говорит. Останавливаем звук
            # прямо из VAD-потока: не ждём планировщика asyncio, иначе
            # занятый event loop добавит к задержке десятки миллисекунд.
            if (
                speaking_now
                and not barge_fired
                and speech_run >= self.barge_in_frames
                and time.monotonic() >= echo_ready_at
            ):
                barge_fired = True
                self._barge_in_now()

            # 2) сбор фразы: pre-roll + всё, что после старта речи
            if not collecting:
                self.pre_roll.append(frame)
                if speech_run >= self.barge_in_frames:
                    collecting = True
                    frames_in_utterance = 0
                    utterance = list(self.pre_roll)
                    self.pre_roll.clear()
            else:
                utterance.append(frame)
                frames_in_utterance += 1
                if (
                    silence_run >= self.end_silence_frames
                    or frames_in_utterance >= self.max_frames
                ):
                    collecting = False
                    barge_fired = False
                    if frames_in_utterance >= self.min_speech_frames:
                        pcm = np.concatenate(utterance)
                        self._call_soon(self._dispatch_utterance, pcm)
                    utterance = []
                    echo_ready_at = time.monotonic()

    # -- доставка в asyncio-loop ------------------------------------------
    def _call_soon(self, callback, *args) -> None:
        try:
            self.loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            pass  # loop уже закрыт — сервис останавливается

    def _dispatch_utterance(self, pcm: np.ndarray) -> None:
        logger.info("VAD: фраза %.1f с", len(pcm) / SAMPLE_RATE)
        asyncio.ensure_future(self.on_utterance(pcm))

    def _fire_barge_in(self) -> None:
        """Совместимый вход для тестов и внешних вызовов."""
        self._barge_in_now()

    def _barge_in_now(self) -> None:
        if not self.ctx.speaking:
            return
        self.ctx.bump_epoch()
        self.ctx.set_speaking(False)
        started = time.perf_counter()
        try:
            self.stop_tts()
        except Exception:  # noqa: BLE001 — прерывание важнее аккуратности
            logger.exception("Не удалось остановить TTS")
        latency_ms = (time.perf_counter() - started) * 1000.0
        logger.info("barge_in latency_ms=%.1f", latency_ms)
        self._call_soon(self._notify_barge_in)

    def _notify_barge_in(self) -> None:
        try:
            self.on_barge_in()
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка обработчика barge-in")
