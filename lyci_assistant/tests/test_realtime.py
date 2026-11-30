# -*- coding: utf-8 -*-
"""Realtime-режим: контекст, дедуп кадров, barge-in и отмена старых ответов."""
import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from realtime.audio_manager import AudioManager  # noqa: E402
from realtime.context_manager import ContextManager, ScreenSnapshot  # noqa: E402
from realtime.pipeline import ReplyPipeline  # noqa: E402
from realtime.vision_manager import dhash, hash_distance  # noqa: E402


def _snapshot(**overrides) -> ScreenSnapshot:
    values = {
        "ts": time.monotonic(),
        "window_title": "Векторные базы данных — Хабр",
        "process_name": "chrome.exe",
        "ocr_text": "векторные базы данных обзор",
    }
    values.update(overrides)
    return ScreenSnapshot(**values)


# --------------------------------------------------------------------------
# ContextManager
# --------------------------------------------------------------------------

def test_prompt_block_contains_window_process_and_text():
    ctx = ContextManager()
    ctx.update_screen(_snapshot())

    block = ctx.prompt_block()

    assert "chrome.exe" in block
    assert "Хабр" in block
    assert "векторные базы данных" in block


def test_prompt_block_reports_idle():
    ctx = ContextManager()
    ctx.update_screen(_snapshot())
    ctx.update_idle(65)

    assert "бездействует" in ctx.prompt_block()


def test_prompt_block_expires_stale_screen():
    ctx = ContextManager()
    ctx.update_screen(_snapshot(ts=time.monotonic() - 120))

    assert ctx.prompt_block(max_age=30) == ""


def test_epoch_grows_on_each_bump():
    ctx = ContextManager()
    assert ctx.epoch == 0
    assert ctx.bump_epoch() == 1
    assert ctx.bump_epoch() == 2
    assert ctx.epoch == 2


def test_pause_does_not_stop_speaking_state():
    ctx = ContextManager()
    ctx.set_speaking(True)
    ctx.set_paused(True)

    assert ctx.paused is True
    assert ctx.speaking is True


# --------------------------------------------------------------------------
# Дедупликация кадров
# --------------------------------------------------------------------------

def _gradient_image(inverted: bool = False):
    from PIL import Image

    values = np.tile(np.arange(16, dtype=np.uint16), (16, 1)) * 16
    if inverted:
        values = 255 - values
    return Image.fromarray(values.astype(np.uint8))


def test_dhash_detects_opposite_frames():
    distance = hash_distance(dhash(_gradient_image()), dhash(_gradient_image(True)))
    # dHash 16×16 даёт 15 сравнений на строку = 240 бит; инверсия меняет все
    assert distance == 240


def test_dhash_identical_frames():
    assert hash_distance(dhash(_gradient_image()), dhash(_gradient_image())) == 0


def test_windows_ocr_empty_result_does_not_use_slow_fallback(monkeypatch):
    """Пустой кадр — это ответ OCR, а не повод запускать RapidOCR."""
    import realtime.vision_manager as vm

    fallback_calls: list[int] = []
    monkeypatch.setattr(vm, "_windows_ocr", lambda _image: "")
    monkeypatch.setattr(
        vm, "_rapidocr", lambda _image: fallback_calls.append(1) or "text"
    )

    assert vm.ocr_text(object()) == ""
    assert fallback_calls == []


def test_ocr_falls_back_when_windows_ocr_unavailable(monkeypatch):
    import realtime.vision_manager as vm

    monkeypatch.setattr(vm, "_windows_ocr", lambda _image: None)
    monkeypatch.setattr(vm, "_rapidocr", lambda _image: "fallback-текст")

    assert vm.ocr_text(object()) == "fallback-текст"


# --------------------------------------------------------------------------
# Barge-in
# --------------------------------------------------------------------------

def _make_audio(ctx, **kwargs):
    loop = asyncio.new_event_loop()
    fired: list[int] = []
    stopped: list[float] = []

    async def on_utterance(_pcm):  # pragma: no cover — в тестах не нужен
        return None

    audio = AudioManager(
        ctx,
        loop=loop,
        on_utterance=on_utterance,
        on_barge_in=lambda: fired.append(1),
        stop_tts=lambda: stopped.append(time.perf_counter()),
        **kwargs,
    )
    return audio, loop, fired, stopped


def test_vad_worker_fires_barge_in_without_event_loop():
    """VAD-поток сам останавливает TTS — не ждёт свободного asyncio-loop."""
    import threading

    from realtime.audio_manager import FRAME

    ctx = ContextManager()
    ctx.set_speaking(True)
    audio, loop, _fired, stopped = _make_audio(ctx, echo_guard_ms=0)
    audio._is_speech = lambda _frame, rms: rms > 0.05
    worker = threading.Thread(target=audio._vad_loop, daemon=True)
    worker.start()
    try:
        frame = np.full(FRAME, 0.3, dtype=np.float32)
        for _ in range(4):
            audio._queue.put(frame)
            time.sleep(0.02)
        deadline = time.perf_counter() + 1.0
        while ctx.epoch == 0 and time.perf_counter() < deadline:
            time.sleep(0.005)
    finally:
        audio._stop.set()
        worker.join(timeout=2.0)
        loop.close()

    assert ctx.epoch == 1, "три кадра речи должны прервать озвучку"
    assert stopped, "TTS должен остановиться сразу в VAD-потоке"


def test_barge_in_bumps_epoch_stops_tts_and_calls_handler():
    ctx = ContextManager()
    ctx.set_speaking(True)
    audio, loop, fired, stopped = _make_audio(ctx)
    try:
        audio._fire_barge_in()
        # TTS останавливается сразу в VAD-потоке, а обработчик получает
        # управление в asyncio-loop — прокручиваем очередь колбэков.
        loop.run_until_complete(asyncio.sleep(0))
    finally:
        loop.close()

    assert stopped, "TTS должен быть остановлен"
    assert fired == [1]
    assert ctx.epoch == 1
    assert ctx.speaking is False


def test_barge_in_ignored_when_silent():
    ctx = ContextManager()
    ctx.set_speaking(False)
    audio, loop, fired, stopped = _make_audio(ctx)
    try:
        audio._fire_barge_in()
    finally:
        loop.close()

    assert stopped == []
    assert fired == []
    assert ctx.epoch == 0


def test_barge_in_frame_budget_is_three_frames():
    ctx = ContextManager()
    audio, loop, _fired, _stopped = _make_audio(ctx, barge_in_ms=96)
    try:
        assert audio.barge_in_frames == 3
    finally:
        loop.close()


# --------------------------------------------------------------------------
# ReplyPipeline
# --------------------------------------------------------------------------

class FakeTTS:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.stopped = 0

    def reset(self) -> None:
        pass

    def stop(self) -> None:
        self.stopped += 1

    async def speak_async(self, text, on_volume=None, *, should_continue=None):
        if should_continue is not None and not should_continue():
            return
        self.spoken.append(text)


class FakeAssistant:
    config = SimpleNamespace(exit_commands=("выход",))

    def __init__(self, ctx: ContextManager, *, stale: bool = False) -> None:
        self.ctx = ctx
        self.stale = stale
        self.tts = FakeTTS()
        self.stt = None

    def _try_handle_rating_command(self, _text: str) -> bool:
        return False

    def _finalize_pending_with_default(self) -> None:
        pass

    def generate_reply(self, _text: str, *, screen_context: str = "") -> str:
        if self.stale:
            # Пока «думала», пользователь перебил — epoch уже другой
            self.ctx.bump_epoch()
        return "Ответ Люси"

    def _commit_turn(self, _user: str, _answer: str) -> None:
        pass

    def process_speech_volume(self, _volume: float) -> None:
        pass

    def _error_reply(self, error: Exception) -> str:
        return str(error)


class FakeSTT:
    def transcribe_pcm(self, _pcm) -> str:
        return "привет"


def test_pipeline_speaks_fresh_answer():
    async def scenario():
        ctx = ContextManager()
        assistant = FakeAssistant(ctx)
        pipeline = ReplyPipeline(ctx, assistant)
        epoch = ctx.bump_epoch()

        await pipeline._reply("привет", epoch)
        return assistant.tts.spoken

    assert asyncio.run(scenario()) == ["Ответ Люси"]


def test_pipeline_drops_answer_after_barge_in():
    async def scenario():
        ctx = ContextManager()
        assistant = FakeAssistant(ctx, stale=True)
        texts: list[str] = []
        pipeline = ReplyPipeline(ctx, assistant, on_text=texts.append)
        epoch = ctx.bump_epoch()

        await pipeline._reply("привет", epoch)
        return assistant.tts.spoken, texts

    spoken, texts = asyncio.run(scenario())

    assert spoken == [], "устаревший ответ нельзя озвучивать"
    assert texts == [], "устаревший ответ нельзя показывать"


def test_handle_utterance_bumps_epoch():
    async def scenario():
        ctx = ContextManager()
        assistant = FakeAssistant(ctx)
        assistant.stt = FakeSTT()
        pipeline = ReplyPipeline(ctx, assistant)

        await pipeline.handle_utterance(np.zeros(1600, dtype=np.float32))
        epoch = ctx.epoch
        pipeline.cancel()
        return epoch

    assert asyncio.run(scenario()) == 1


def test_exit_command_does_not_start_reply():
    async def scenario():
        ctx = ContextManager()
        assistant = FakeAssistant(ctx)
        assistant.stt = FakeSTT()
        exited: list[int] = []
        pipeline = ReplyPipeline(ctx, assistant, on_exit=lambda: exited.append(1))

        class ExitSTT:
            def transcribe_pcm(self, _pcm) -> str:
                return "выход"

        assistant.stt = ExitSTT()
        await pipeline.handle_utterance(np.zeros(1600, dtype=np.float32))
        return exited, ctx.epoch

    exited, epoch = asyncio.run(scenario())

    assert exited == [1]
    assert epoch == 0
