# ============================================================
# Зрение рабочего стола: активное окно, захват, OCR, опционально VLM
# ============================================================
"""Фоновый цикл описания экрана.

Принципы, чтобы не грузить CPU/GPU на 100%:
- один снимок в работе (`asyncio.Semaphore(1)`), устаревшие кадры не копятся;
- захватывается активное окно (а не весь 4K-стол), с fallback на монитор;
- дедупликация по dHash: OCR только при заметном изменении кадра;
- OCR идёт в отдельном однопоточном executor и НЕ блокирует event loop;
  пока предыдущий кадр распознаётся, новые не ставятся в очередь;
- OCR: сначала Windows.Media.Ocr (быстро и с русским языком), затем
  RapidOCR как кроссплатформенный fallback;
- тяжёлые операции (`mss`, Pillow) — в `asyncio.to_thread`.

Модуль импортируется без `mss`/`rapidocr`: зависимости подгружаются лениво,
а `missing_dependencies()` позволяет честно предупредить пользователя.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import io
import logging
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from .context_manager import ContextManager, ScreenSnapshot

logger = logging.getLogger("lucy.vision")

_TARGET_WIDTH = 800
_OCR_SIZE = (1024, 640)
_MIN_REGION = (200, 150)

_ocr_engine = None
_ocr_failed = False
_windows_ocr_lang: str | None | bool = False  # False = ещё не проверяли
_mss_local = threading.local()


def missing_dependencies() -> list[str]:
    """Каких пакетов не хватает для полноценного зрения."""
    missing: list[str] = []
    for module, package in (
        ("mss", "mss"),
        ("PIL", "Pillow"),
        ("psutil", "psutil"),
    ):
        try:
            __import__(module)
        except ImportError:
            missing.append(package)
    return missing


@dataclass(slots=True)
class CapturedFrame:
    image: object          # уменьшенный кадр: хеш, VLM, промпт
    ocr_image: object      # исходное разрешение: Windows OCR читает мелкий текст
    image_hash: int
    window_title: str
    process_name: str
    width: int
    height: int


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


class _Rect(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def idle_seconds() -> float:
    """Сколько секунд пользователь не трогал клавиатуру и мышь."""
    if sys.platform != "win32":
        return 0.0
    try:
        info = _LastInputInfo()
        info.cbSize = ctypes.sizeof(_LastInputInfo)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return 0.0
        millis = ctypes.windll.kernel32.GetTickCount() - info.dwTime
        return max(0.0, millis / 1000.0)
    except Exception:  # noqa: BLE001 — idle-детект не критичен
        return 0.0


def _foreground() -> tuple[int, str, str]:
    """(hwnd, заголовок, процесс) активного окна."""
    if sys.platform != "win32":
        return 0, "", ""
    try:
        import psutil

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return 0, "", ""
        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        try:
            process = psutil.Process(pid.value).name()
        except psutil.Error:
            process = ""
        return int(hwnd), buffer.value.strip(), process
    except Exception:  # noqa: BLE001 — без окна зрение продолжает работать
        return 0, "", ""


def active_window() -> tuple[str, str]:
    """(заголовок, имя процесса) активного окна; пустые строки при ошибке."""
    _hwnd, title, process = _foreground()
    return title, process


def _region_for(hwnd: int, monitor: dict) -> dict:
    """Прямоугольник активного окна, вписанный в монитор (или весь монитор)."""
    if not hwnd:
        return monitor
    try:
        rect = _Rect()
        if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return monitor
    except Exception:  # noqa: BLE001
        return monitor
    left = max(monitor["left"], rect.left)
    top = max(monitor["top"], rect.top)
    right = min(monitor["left"] + monitor["width"], rect.right)
    bottom = min(monitor["top"] + monitor["height"], rect.bottom)
    if right - left < _MIN_REGION[0] or bottom - top < _MIN_REGION[1]:
        return monitor
    return {
        "left": left,
        "top": top,
        "width": right - left,
        "height": bottom - top,
    }


def _capture_screen() -> tuple[object, object, str, str]:
    """Захват активного окна: (уменьшенный кадр, кадр в исходном размере, окно, процесс)."""
    import mss
    from PIL import Image

    hwnd, title, process = _foreground()
    screen = getattr(_mss_local, "screen", None)
    if screen is None:
        screen = mss.mss()
        screen.compression_level = 0
        _mss_local.screen = screen
    monitor = screen.monitors[0]
    shot = screen.grab(_region_for(hwnd, monitor))
    full = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    preview = full
    if full.width > _TARGET_WIDTH:
        ratio = _TARGET_WIDTH / full.width
        preview = full.resize(
            (_TARGET_WIDTH, max(1, int(full.height * ratio))),
            Image.Resampling.BILINEAR,
        )
    return preview, full, title, process


def dhash(image) -> int:
    """Difference hash: дешёвая проверка «кадр изменился»."""
    small = image.convert("L").resize((16, 16))
    array = np.asarray(small, dtype=np.int16)
    bits = array[:, :-1] > array[:, 1:]
    value = 0
    for bit in bits.flatten():
        value = (value << 1) | int(bit)
    return value


def hash_distance(left: int, right: int) -> int:
    """Сколько бит различаются (0 — кадры идентичны)."""
    return (left ^ right).bit_count()


def capture() -> CapturedFrame:
    """Снять активное окно, уменьшить для хеша и сохранить полный кадр для OCR."""
    preview, full, title, process = _capture_screen()
    return CapturedFrame(
        image=preview,
        ocr_image=full,
        image_hash=dhash(preview),
        window_title=title,
        process_name=process,
        width=preview.width,
        height=preview.height,
    )


def _windows_language() -> str | None:
    """Язык Windows OCR с приоритетом русского; None — Windows OCR недоступен."""
    global _windows_ocr_lang
    if _windows_ocr_lang is not False:
        return _windows_ocr_lang  # type: ignore[return-value]
    language: str | None = None
    try:
        from winocr import OcrEngine

        tags = [item.language_tag for item in OcrEngine.available_recognizer_languages]
        language = next(
            (tag for tag in tags if tag.lower().startswith("ru")),
            tags[0] if tags else None,
        )
        if language is None:
            logger.info("Windows OCR: нет установленных языков распознавания")
        else:
            logger.info("Windows OCR: язык %s", language)
    except Exception as error:  # noqa: BLE001 — работаем через RapidOCR
        logger.info("Windows OCR недоступен (%s), использую RapidOCR", error)
    _windows_ocr_lang = language
    return language


def _windows_ocr(image) -> str | None:
    """Быстрый OCR Windows.Media.Ocr.

    `None` — движок недоступен или упал (тогда нужен fallback);
    `""` — движок работал, но текста на кадре нет.
    """
    language = _windows_language()
    if language is None:
        return None
    try:
        import winocr

        async def recognize():
            return await winocr.recognize_pil(image, language)

        result = asyncio.run(recognize())
    except Exception:  # noqa: BLE001 — один сбой не отключает зрение
        logger.exception("Windows OCR не смог распознать кадр")
        return None
    lines = [getattr(line, "text", "") for line in (result.lines or [])]
    return " ".join(text for text in lines if text)[:1500]


def _rapidocr(image) -> str:
    """Кроссплатформенный fallback: RapidOCR (кириллицу читает хуже)."""
    global _ocr_engine, _ocr_failed
    if _ocr_failed:
        return ""
    if _ocr_engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR

            _ocr_engine = RapidOCR(intra_op_num_threads=4)
        except Exception as error:  # noqa: BLE001 — без OCR живём
            _ocr_failed = True
            logger.warning("OCR недоступен (%s), работаю без текста экрана", error)
            return ""
    prepared = image.copy()
    prepared.thumbnail(_OCR_SIZE)
    try:
        result, _ = _ocr_engine(np.asarray(prepared))
    except Exception:  # noqa: BLE001
        logger.exception("OCR упал на кадре")
        return ""
    lines = [str(line[1]) for line in (result or []) if len(line) > 1]
    return " ".join(lines)[:1500]


def ocr_text(image) -> str:
    """Локальное распознавание текста. Пустая строка, если OCR недоступен.

    `image` должен быть в исходном разрешении: Windows OCR теряет мелкий
    текст после сильного уменьшения.
    """
    text = _windows_ocr(image)
    if text is not None:
        return text
    return _rapidocr(image)


class GeminiDescriber:
    """Опциональное описание скриншота через OpenAI-совместимый API.

    По умолчанию выключено: изображения уходят в облако. Включается
    настройкой `realtime_vlm_enabled`.
    """

    def __init__(self, provider, *, min_interval: float = 10.0) -> None:
        self.provider = provider
        self.min_interval = min_interval
        self._lock = asyncio.Lock()
        self._last_call = 0.0

    async def describe(self, image, window_title: str, process_name: str) -> str:
        now = time.monotonic()
        if now - self._last_call < self.min_interval:
            return ""
        async with self._lock:
            self._last_call = time.monotonic()
            buffer = io.BytesIO()
            copy = image.copy()
            copy.thumbnail((1024, 1024))
            copy.save(buffer, format="JPEG", quality=70)
            url = (
                "data:image/jpeg;base64,"
                + base64.b64encode(buffer.getvalue()).decode("ascii")
            )
            messages = [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "Опиши одним коротким предложением, чем занят "
                                "пользователь на экране. Не выдумывай. "
                                f"Активное окно: {process_name} — {window_title}."
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": url}},
                    ],
                }
            ]
            try:
                return (
                    await asyncio.to_thread(self.provider.complete, messages)
                ).strip()[:300]
            except Exception:  # noqa: BLE001 — описание не критично
                logger.exception("VLM не смог описать экран")
                return ""


class VisionManager:
    """Один фоновый цикл: снимок → дедуп → OCR → ContextManager."""

    def __init__(
        self,
        ctx: ContextManager,
        *,
        idle_interval: float = 2.0,
        active_interval: float = 0.9,
        min_ocr_interval: float = 1.5,
        change_threshold: int = 24,
        ocr_enabled: bool = True,
        describer: GeminiDescriber | None = None,
    ) -> None:
        self.ctx = ctx
        self.idle_interval = max(0.2, idle_interval)
        self.active_interval = max(0.2, active_interval)
        self.min_ocr_interval = max(0.0, min_ocr_interval)
        self.change_threshold = max(1, change_threshold)
        self.ocr_enabled = ocr_enabled
        self.describer = describer
        self._last_hash: int | None = None
        self._last_window: tuple[str, str] = ("", "")
        self._last_ocr = 0.0
        self._semaphore = asyncio.Semaphore(1)
        # OCR — единственный воркер: параллельные распознавания только
        # конкурируют за CPU и не дают более свежий текст.
        self._ocr_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="lucy-ocr",
        )
        self._ocr_future: Future | None = None
        self._ocr_dirty = False
        self._discard_ocr = False
        self._last_text = ""
        self._slow_ocr_warned = 0.0
        self._ocr_slow = False

    async def run(self, stop: asyncio.Event) -> None:
        missing = missing_dependencies()
        if missing:
            logger.warning(
                "Зрение отключено: не установлены %s. "
                "Установи: pip install -r requirements.txt",
                ", ".join(missing),
            )
            await stop.wait()
            return

        logger.info(
            "Зрение запущено: интервал %.1f–%.1f с, OCR %s",
            self.active_interval, self.idle_interval,
            "вкл" if self.ocr_enabled else "выкл",
        )
        try:
            while not stop.is_set():
                started = time.perf_counter()
                try:
                    await self._tick()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 — зрение не должно ронять сервис
                    logger.exception("Сбой цикла зрения")
                self.ctx.update_idle(idle_seconds())
                interval = (
                    self.idle_interval
                    if self.ctx.idle_seconds > 30
                    else self.active_interval
                )
                elapsed = time.perf_counter() - started
                await self._sleep(max(0.05, interval - elapsed), stop)
        finally:
            self._ocr_pool.shutdown(wait=False, cancel_futures=True)

    async def _tick(self) -> None:
        if self.ctx.paused:
            return
        async with self._semaphore:  # backpressure: один кадр за раз
            frame = await asyncio.to_thread(capture)
            window = (frame.window_title, frame.process_name)
            changed = (
                self._last_hash is None
                or hash_distance(self._last_hash, frame.image_hash)
                >= self.change_threshold
            )
            window_changed = window != self._last_window
            if window_changed:
                # Текст прошлого окна к новому не относится. OCR, который
                # уже выполняется по старому кадру, тоже не применяем —
                # иначе 10–15 с в промпте висел бы чужой текст.
                self._last_text = ""
                self._ocr_dirty = True
                if self._ocr_future is not None:
                    self._discard_ocr = True
            ocr_updated = self._collect_ocr_result()
            if not changed and not window_changed and not ocr_updated:
                # Кадр не изменился, но OCR мог завершиться вхолостую
                # (например, отброшен после смены окна) — добираем текст.
                self._maybe_start_ocr(frame.ocr_image)
                return
            self._last_hash = frame.image_hash
            self._last_window = window

            if changed:
                self._ocr_dirty = True

            self._maybe_start_ocr(frame.ocr_image)

            description = ""
            if self.describer is not None:
                description = await self.describer.describe(
                    frame.image, frame.window_title, frame.process_name,
                )

            self.ctx.update_screen(
                ScreenSnapshot(
                    ts=time.monotonic(),
                    window_title=frame.window_title,
                    process_name=frame.process_name,
                    ocr_text=self._last_text,
                    description=description,
                    image_hash=frame.image_hash,
                    width=frame.width,
                    height=frame.height,
                )
            )

    def _collect_ocr_result(self) -> bool:
        future = self._ocr_future
        if future is None or not future.done():
            return False
        elapsed = time.monotonic() - self._last_ocr
        try:
            text = future.result()
        except Exception:  # noqa: BLE001
            logger.exception("OCR завершился ошибкой")
            text = ""
        if self._discard_ocr:
            text = ""  # результат относится к предыдущему окну
            self._discard_ocr = False
        updated = text != self._last_text
        self._last_text = text
        self._ocr_future = None
        if elapsed > 6.0 and time.monotonic() - self._slow_ocr_warned > 60.0:
            self._slow_ocr_warned = time.monotonic()
            logger.warning(
                "OCR медленный: %.1f с на кадр. Можно отключить "
                "realtime_ocr_enabled или уменьшить окно.",
                elapsed,
            )
        self._ocr_slow = elapsed > 5.0
        return updated

    def _maybe_start_ocr(self, image) -> None:
        if not self.ocr_enabled or self._ocr_future is not None:
            return
        # Медленный OCR не должен запускаться на каждое изменение кадра:
        # окно и процесс обновляются всегда, текст — реже.
        interval = max(self.min_ocr_interval, 20.0) if self._ocr_slow else self.min_ocr_interval
        if not self._ocr_dirty and time.monotonic() - self._last_ocr < interval:
            return
        self._ocr_dirty = False
        self._discard_ocr = False
        self._last_ocr = time.monotonic()
        # Копия: к следующему тику frame.image уже не нужен, а OCR может
        # выполняться ещё несколько секунд.
        self._ocr_future = self._ocr_pool.submit(ocr_text, image.copy())

    @staticmethod
    async def _sleep(seconds: float, stop: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
