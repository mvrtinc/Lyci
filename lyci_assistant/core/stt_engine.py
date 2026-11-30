# ============================================================
# Распознавание речи (Google Web Speech API)
# ============================================================

import logging
from core.requests import check_cancelled

import speech_recognition as sr

from config import AppConfig
from core.stt_corrections import apply_stt_corrections

logger = logging.getLogger("lucy.stt")


class STTEngine:
    """Слушает микрофон и возвращает распознанный текст."""

    def __init__(self, config: AppConfig):
        self.config = config
        self._recognizer = sr.Recognizer()
        self._microphone = None
        self._apply_recognizer_settings()

    def _apply_recognizer_settings(self) -> None:
        self._recognizer.operation_timeout = float(self.config.timeout)
        self._recognizer.energy_threshold = self.config.stt_energy_threshold
        self._recognizer.dynamic_energy_threshold = self.config.stt_dynamic_energy
        self._recognizer.pause_threshold = self.config.stt_pause_threshold
        self._recognizer.phrase_threshold = self.config.stt_phrase_threshold
        self._recognizer.non_speaking_duration = self.config.stt_non_speaking_duration

    def update_config(self, config: AppConfig) -> None:
        self.config = config
        self._apply_recognizer_settings()

    def _recognize_audio(self, audio: sr.AudioData) -> str | None:
        check_cancelled()
        try:
            return self._recognizer.recognize_google(
                audio,
                language=self.config.stt_language,
            ).strip()
        except sr.UnknownValueError:
            logger.debug("Речь не распознана")
            return None
        except sr.RequestError as error:
            check_cancelled()
            logger.error("Ошибка STT API: %s", error)
            raise

    def transcribe_pcm(self, pcm) -> str | None:
        """Распознать готовый PCM-буфер (float32, 16 кГц, моно).

        Realtime-режим сам делает endpointing по VAD, поэтому `listen()`
        с его таймаутами не нужен: на вход приходит уже нарезанная фраза.
        Ошибки сети не бросаем наружу — голосовой цикл не должен падать.
        """
        import numpy as np

        samples = np.asarray(pcm, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return None
        samples = np.clip(samples, -1.0, 1.0)
        audio = sr.AudioData(
            (samples * 32767.0).astype(np.int16).tobytes(),
            16000,
            2,
        )
        try:
            text = self._recognize_audio(audio)
        except sr.RequestError:
            return None
        if not text:
            return None
        corrected = apply_stt_corrections(text)
        if corrected != text:
            logger.info("STT исправление: %r -> %r", text, corrected)
        return corrected

    def _capture_phrase(self, source: sr.AudioSource, *, timeout: float) -> str | None:
        check_cancelled()
        try:
            audio = self._recognizer.listen(
                source,
                timeout=timeout,
                phrase_time_limit=self.config.stt_phrase_limit,
            )
        except sr.WaitTimeoutError:
            return None
        check_cancelled()
        return self._recognize_audio(audio)

    def listen(self) -> str | None:
        """
        Слушает одну или две части фразы:
        1) основная реплика;
        2) продолжение, если пользователь сделал паузу и ещё говорит.
        """
        check_cancelled()
        self._apply_recognizer_settings()
        segments: list[str] = []
        if self._microphone is None:
            self._microphone = sr.Microphone()
        with self._microphone as source:
            self._recognizer.adjust_for_ambient_noise(
                source,
                duration=self.config.stt_ambient_duration,
            )

            first = self._capture_phrase(
                source,
                timeout=float(self.config.stt_listen_timeout),
            )
            if first:
                segments.append(first)
                logger.info("STT фрагмент 1: %s", first)

            if first and self.config.stt_continue_timeout > 0:
                continuation = self._capture_phrase(
                    source,
                    timeout=float(self.config.stt_continue_timeout),
                )
                if continuation:
                    segments.append(continuation)
                    logger.info("STT фрагмент 2: %s", continuation)

        if not segments:
            return None

        raw = " ".join(segments).strip()
        corrected = apply_stt_corrections(raw)
        if corrected != raw:
            logger.info("STT исправление: %r -> %r", raw, corrected)
        return corrected
