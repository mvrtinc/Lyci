# ============================================================
# Синтез речи: Edge-TTS / Silero / XTTS + pygame
# ============================================================

import asyncio
import logging
import os
import re
import sys
import tempfile
import threading
import time
from collections.abc import Callable

import edge_tts
import librosa
import numpy as np
import pygame
import soundfile as sf
import torch

from config import AppConfig, VOICES_DIR
from core.text_cleanup import clean_for_speech

logger = logging.getLogger("lucy.tts")

VolumeCallback = Callable[[float], None]
_PARENT_DIR = str(VOICES_DIR.parent)

_silero_model = None
_silero_lock = threading.Lock()
_edge_dariya_warned = False


def clean_text_for_speech(text: str) -> str:
    return clean_for_speech(text)


def split_for_tts(text: str, max_len: int = 100) -> list[str]:
    """Разбивает текст на короткие фразы — быстрее старт озвучки."""
    parts = re.split(r"(?<=[.!?…])\s+", text)
    chunks: list[str] = []
    buffer = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if buffer and len(buffer) + len(part) + 1 <= max_len:
            buffer = f"{buffer} {part}"
        elif buffer:
            chunks.append(buffer)
            buffer = part
        else:
            buffer = part
    if buffer:
        chunks.append(buffer)
    return chunks if chunks else ([text] if text else [])


def _get_silero_model():
    global _silero_model
    with _silero_lock:
        if _silero_model is None:
            logger.info("Загрузка Silero TTS (один раз)...")
            model, _ = torch.hub.load(
                repo_or_dir="snakers4/silero-models",
                model="silero_tts",
                language="ru",
                speaker="v4_ru",
                trust_repo=True,
            )
            model.to(torch.device("cpu"))
            _silero_model = model
        return _silero_model


def _import_xtts():
    if _PARENT_DIR not in sys.path:
        sys.path.insert(0, _PARENT_DIR)
    import xtts_engine

    return xtts_engine


class TTSEngine:
    """Быстрые движки: Edge-TTS, Silero. Медленный: XTTS v2."""

    def __init__(self, config: AppConfig):
        self.config = config
        self._stop_event = threading.Event()
        self._pygame_ready = False
        self._playback_lock = threading.Lock()

    def update_config(self, config: AppConfig) -> None:
        self.config = config

    def stop(self) -> None:
        with self._playback_lock:
            self._stop_event.set()
            if self._pygame_ready:
                try:
                    pygame.mixer.music.stop()
                except Exception:
                    pass

    def reset(self) -> None:
        self._stop_event.clear()

    def _init_pygame(self) -> None:
        if not self._pygame_ready:
            pygame.mixer.init()
            self._pygame_ready = True

    def _get_xtts_reference(self) -> str:
        if self.config.xtts_reference_wav and os.path.exists(self.config.xtts_reference_wav):
            return self.config.xtts_reference_wav
        xtts = _import_xtts()
        return xtts.get_reference_path(_PARENT_DIR)

    async def _synthesize_edge(self, text: str, path: str) -> None:
        communicate = edge_tts.Communicate(
            text,
            self.config.edge_tts_voice,
            rate=self.config.edge_tts_rate,
        )
        await communicate.save(path)

    def _synthesize_silero_sync(self, text: str, path: str) -> None:
        model = _get_silero_model()
        sample_rate = 24000
        audio = model.apply_tts(
            text=text,
            speaker=self.config.silero_speaker,
            sample_rate=sample_rate,
        )
        audio_np = audio.numpy() if hasattr(audio, "numpy") else np.array(audio)
        sf.write(path, audio_np, sample_rate)

    async def _synthesize_xtts(self, text: str, path: str) -> None:
        xtts = _import_xtts()
        reference = self._get_xtts_reference()

        def _synthesize() -> str:
            # Ленивая автозагрузка: без неё require_xtts_model бросает ошибку,
            # пока пользователь не нажал «Загрузить в память» в настройках
            if not xtts.is_model_in_memory():
                logger.info("XTTS: загружаю модель в память (1–3 мин на CPU)...")
                xtts.load_xtts_model_to_memory(
                    lambda msg: logger.info("XTTS: %s", msg)
                )
            return xtts.synthesize_to_file(
                text,
                reference,
                self.config.xtts_language,
                lambda msg: logger.info("XTTS: %s", msg),
            )

        wav_path = await asyncio.to_thread(_synthesize)
        import shutil

        shutil.copy(wav_path, path)
        try:
            os.remove(wav_path)
        except OSError:
            pass

    def _prepare_audio_for_playback(self, source_path: str, *, use_silero_speed: bool) -> str:
        audio, sample_rate = librosa.load(source_path, sr=None, mono=True)
        audio, _ = librosa.effects.trim(audio, top_db=self.config.tts_trim_silence_db)
        if len(audio) == 0:
            audio = np.zeros(int(sample_rate * 0.05), dtype=np.float32)

        if use_silero_speed:
            speed = self.config.tts_silero_speed
            if speed > 1.0:
                audio = librosa.effects.time_stretch(audio, rate=speed)

        audio = np.clip(audio * self.config.tts_volume, -1.0, 1.0)

        fd, play_path = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        sf.write(play_path, audio, sample_rate)
        return play_path

    async def _synthesize_chunk_raw(self, text: str) -> tuple[str, bool]:
        """Синтез одной фразы. Возвращает (путь, нужно_ли_ускорение_silero)."""
        global _edge_dariya_warned

        engine = self.config.tts_engine
        if engine == "xtts":
            fd, path = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            await self._synthesize_xtts(text, path)
            return path, False

        if engine == "silero":
            fd, path = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            await asyncio.to_thread(self._synthesize_silero_sync, text, path)
            return path, True

        if engine == "edge" and self.config.edge_tts_voice not in (
            "ru-RU-SvetlanaNeural",
            "ru-RU-DmitryNeural",
            "ru-RU-DariyaNeural",
        ):
            if not _edge_dariya_warned:
                logger.info(
                    "Голос %s не подтверждён, используется Silero (%s)",
                    self.config.edge_tts_voice,
                    self.config.silero_speaker,
                )
                _edge_dariya_warned = True
            fd, path = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            await asyncio.to_thread(self._synthesize_silero_sync, text, path)
            return path, True

        fd, path = tempfile.mkstemp(suffix=".mp3")
        os.close(fd)
        try:
            await self._synthesize_edge(text, path)
            return path, False
        except Exception as error:
            if not _edge_dariya_warned:
                logger.warning(
                    "Edge TTS (%s) недоступен (%s), fallback на Silero (%s)",
                    self.config.edge_tts_voice,
                    error,
                    self.config.silero_speaker,
                )
                _edge_dariya_warned = True
            try:
                os.remove(path)
            except OSError:
                pass
            fd, path = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            await asyncio.to_thread(self._synthesize_silero_sync, text, path)
            return path, True

    async def _synthesize_chunk(self, text: str) -> str:
        raw_path, use_silero_speed = await self._synthesize_chunk_raw(text)
        try:
            return await asyncio.to_thread(
                self._prepare_audio_for_playback,
                raw_path,
                use_silero_speed=use_silero_speed,
            )
        finally:
            try:
                os.remove(raw_path)
            except OSError:
                pass

    def _build_lipsync_envelope(self, audio_path: str) -> list[float]:
        audio, sample_rate = librosa.load(audio_path, sr=None, mono=True)
        chunk_size = max(1, int(sample_rate * 0.04))
        envelope = []
        for start in range(0, len(audio), chunk_size):
            chunk = audio[start : start + chunk_size]
            if len(chunk) == 0:
                continue
            rms = float(np.sqrt(np.mean(chunk ** 2)))
            envelope.append(min(1.0, rms * 12.0))
        return envelope

    def _play_with_lipsync(self, audio_path: str, on_volume: VolumeCallback | None) -> None:
        if self._stop_event.is_set():
            return
        self._init_pygame()
        envelope = self._build_lipsync_envelope(audio_path)

        with self._playback_lock:
            if self._stop_event.is_set():
                return
            pygame.mixer.music.load(audio_path)
            pygame.mixer.music.play()

        def lipsync_loop() -> None:
            index = 0
            while pygame.mixer.music.get_busy() and not self._stop_event.is_set():
                if on_volume:
                    value = envelope[index] if index < len(envelope) else 0.0
                    on_volume(value)
                index += 1
                time.sleep(0.04)
            if on_volume:
                on_volume(0.0)

        threading.Thread(target=lipsync_loop, daemon=True).start()

        while pygame.mixer.music.get_busy():
            if self._stop_event.is_set():
                pygame.mixer.music.stop()
                break
            time.sleep(0.02)

        pygame.mixer.music.stop()
        if hasattr(pygame.mixer.music, "unload"):
            pygame.mixer.music.unload()

    async def speak_async(
        self,
        text: str,
        on_volume: VolumeCallback | None = None,
        *,
        should_continue: Callable[[], bool] | None = None,
    ) -> None:
        # A cancelled await cannot stop native synthesis in to_thread. Drain
        # it under a stop flag so no late playback/temp file survives.
        worker = asyncio.create_task(self._speak_chunks(text, on_volume, should_continue=should_continue))
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            self.stop()
            await asyncio.shield(asyncio.gather(worker, return_exceptions=True))
            raise

    async def _speak_chunks(
        self, text: str, on_volume: VolumeCallback | None = None, *,
        should_continue: Callable[[], bool] | None = None,
    ) -> None:
        """Озвучить текст, прерываясь по stop-флагу или внешнему условию.

        `should_continue` проверяется перед синтезом и перед воспроизведением
        каждого чанка: realtime-режим передаёт туда проверку epoch, чтобы
        после barge-in не синтезировать и не проигрывать остаток ответа.
        """
        text = clean_text_for_speech(text)
        if not text or not self.config.tts_enabled:
            return

        def still_wanted() -> bool:
            if self._stop_event.is_set():
                return False
            return should_continue is None or should_continue()

        # XTTS на CPU даёт ~11 с синтеза на 1 с речи — мелкие фразы
        # сокращают паузу до первого слова (остаток догоняет в фоне)
        max_len = 45 if self.config.tts_engine == "xtts" else 100
        chunks = split_for_tts(text, max_len=max_len)
        next_task: asyncio.Task | None = None

        try:
            for index, chunk in enumerate(chunks):
                if not still_wanted():
                    break
                if next_task is None:
                    play_path = await self._synthesize_chunk(chunk)
                else:
                    play_path = await next_task
                    next_task = None
                try:
                    if not still_wanted():
                        break
                    if index + 1 < len(chunks):
                        next_task = asyncio.create_task(self._synthesize_chunk(chunks[index + 1]))
                    await asyncio.to_thread(self._play_with_lipsync, play_path, on_volume)
                finally:
                    try:
                        os.remove(play_path)
                    except OSError:
                        pass
        finally:
            if next_task is not None:
                result = (await asyncio.gather(next_task, return_exceptions=True))[0]
                if isinstance(result, str):
                    try:
                        os.remove(result)
                    except OSError:
                        pass

    def speak(self, text: str, on_volume: VolumeCallback | None = None, *,
              should_continue: Callable[[], bool] | None = None) -> None:
        self.reset()
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(self.speak_async(text, on_volume, should_continue=should_continue))
        except Exception:
            logger.exception("Ошибка озвучки")
            raise
        finally:
            loop.close()
