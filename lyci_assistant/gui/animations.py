# ============================================================
# Анимации и lip sync
# ============================================================

import logging
import math
import random
import time
from collections.abc import Callable

logger = logging.getLogger("lucy.animations")


def calculate_rms(audio_chunk) -> float:
    import numpy as np

    if len(audio_chunk) == 0:
        return 0.0
    return float(np.sqrt(np.mean(audio_chunk ** 2)))


def normalize(value: float, min_val: float = 0.0, max_val: float = 1.0) -> float:
    if max_val <= min_val:
        return 0.0
    return max(0.0, min(1.0, (value - min_val) / (max_val - min_val)))


class LipSyncController:
    """Плавная интерполяция открытия рта по громкости TTS."""

    def __init__(self, on_mouth_change: Callable[[float], None], smooth_factor: float = 0.35):
        self._on_mouth_change = on_mouth_change
        self._smooth_factor = smooth_factor
        self._current = 0.0

    def process_volume(self, volume: float) -> None:
        target = normalize(volume, 0.0, 0.15)
        self._current += (target - self._current) * self._smooth_factor
        self._on_mouth_change(self._current)

    def reset(self) -> None:
        self._current = 0.0
        self._on_mouth_change(0.0)


EMOTION_COLORS = {
    "neutral": ("#FF6EC7", "#2D1B4E"),
    "happy": ("#7CFFB2", "#1B3D2E"),
    "angry": ("#FF4D6D", "#3D1B1B"),
    "surprised": ("#FFD166", "#3D351B"),
    "thinking": ("#7EB6FF", "#1B2A3D"),
}


class IdleAnimator:
    """Процедурные idle-анимации: покачивание головы и мимика."""

    def __init__(self) -> None:
        self._start = time.time()
        self._look_target_x = 0.0
        self._look_target_y = 0.0
        self._look_x = 0.0
        self._look_y = 0.0
        self._next_look_change = 0.0
        self._expression_phase = random.uniform(0.0, math.tau)

    def _elapsed(self) -> float:
        return time.time() - self._start

    def _maybe_change_look(self, now: float) -> None:
        if now < self._next_look_change:
            return
        self._look_target_x = random.uniform(-0.35, 0.35)
        self._look_target_y = random.uniform(-0.2, 0.15)
        self._next_look_change = now + random.uniform(2.5, 5.5)

    def update(self, mouth_open: float = 0.0) -> dict[str, float]:
        t = self._elapsed()
        now = time.time()
        self._maybe_change_look(now)

        smooth = 0.04
        self._look_x += (self._look_target_x - self._look_x) * smooth
        self._look_y += (self._look_target_y - self._look_y) * smooth

        head_x = math.sin(t * 0.55) * 18.0 + math.sin(t * 1.3) * 4.0
        head_y = math.sin(t * 0.42 + 0.8) * 10.0
        head_z = math.sin(t * 0.33 + 1.2) * 6.0
        body_x = math.sin(t * 0.38 + 0.4) * 4.0
        body_y = math.sin(t * 0.29) * 3.0
        breath = (math.sin(t * 1.1) + 1.0) * 0.5

        brow_wave = math.sin(t * 0.25 + self._expression_phase) * 0.15
        mouth_form = math.sin(t * 0.18 + 1.5) * 0.12 if mouth_open < 0.05 else 0.0
        eye_smile = max(0.0, math.sin(t * 0.2 + 2.0)) * 0.2
        cheek = max(0.0, math.sin(t * 0.15 + 3.0)) * 0.35

        return {
            "ParamAngleX": head_x,
            "ParamAngleY": head_y,
            "ParamAngleZ": head_z,
            "ParamBodyAngleX": body_x,
            "ParamBodyAngleY": body_y,
            "ParamBreath": breath,
            "ParamEyeBallX": self._look_x,
            "ParamEyeBallY": self._look_y,
            "ParamBrowLY": brow_wave,
            "ParamBrowRY": brow_wave * 0.9,
            "ParamBrowLX": brow_wave * 0.3,
            "ParamBrowRX": brow_wave * 0.25,
            "ParamMouthForm": mouth_form,
            "ParamEyeLSmile": eye_smile,
            "ParamEyeRSmile": eye_smile,
            "ParamCheek": cheek,
            "ParamHairFront": math.sin(t * 1.8) * 0.4,
            "ParamHairSide": math.sin(t * 1.5 + 0.5) * 0.35,
            "AhogeTwitch": math.sin(t * 2.4) * 0.5,
        }


def emotion_from_text(text: str) -> str:
    """Эмоция ответа для UI (выбор клипа видео-модели).

    Слова подобраны так, чтобы не срабатывать на обычные вопросы:
    прежний триггер «что» совпадал почти с каждой репликой.
    """
    lower = text.lower()
    if any(
        word in lower
        for word in (
            "хах", "ахах", "лол", "смешно", "круто", "класс", "супер",
            "отлично", "пречудесно", "замечательно", "молодец", "умница",
            "понравилось", "обожаю", "здорово", "шикарно",
        )
    ):
        return "happy"
    if any(
        word in lower
        for word in (
            "чёрт", "черт", "бесит", "достало", "ненавижу", "злюсь",
            "раздраж", "надоело", "кошмар", "дерьмо", "мерзко",
        )
    ):
        return "angry"
    if any(
        word in lower
        for word in (
            "ого", "вау", "wow", "серьёзно", "серьезно", "невероят",
            "неожидан", "офигеть", "не может быть", "жуть",
        )
    ):
        return "surprised"
    return "neutral"
