"""Сборка видео-модели Lyci из экспорта ComfyUI.

Скрипт берёт клипы `vtuber/*.mp4` из zip-архива или папки, вырезает
светло-серый фон по кадрам и кодирует прозрачные WebM (VP9 + alpha)
для окна персонажа и мини-аватара.

Запуск (из корня проекта):
    python ui/scripts/build_character_assets.py --source "C:\\path\\export.zip"

Зависимости: opencv-python, numpy, ffmpeg в PATH. Нужны только для
перегенерации ассетов; приложению они не требуются.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import cv2
import numpy as np

STATES = ("idle", "talk", "think", "laugh", "wave")
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT / "ui" / "public" / "character"

# Допуск заливки фона: проходит сквозь плавную тень, но не сквозь контур.
FLOOD_TOLERANCE = 8

# Клипы, которые крутятся по кругу, сшиваем на 12 кадров (0.5 с).
LOOPING_STATES = {"idle", "talk", "think"}
LOOP_FADE_FRAMES = 12


def _find_clips(source: Path, work: Path) -> dict[str, Path]:
    """Вернуть {состояние: путь к mp4} из zip или папки."""
    if source.is_file() and source.suffix.lower() == ".zip":
        unpacked = work / "unpacked"
        with zipfile.ZipFile(source) as archive:
            archive.extractall(unpacked)
        base = unpacked
    elif source.is_dir():
        base = source
    else:
        raise SystemExit(f"Источник не найден: {source}")

    found: dict[str, Path] = {}
    candidates = list(base.rglob("*.mp4"))
    for state in STATES:
        matches = [path for path in candidates if path.name.lower().startswith(state)]
        if not matches:
            raise SystemExit(f"В источнике нет клипа «{state}»")
        found[state] = matches[0]
    return found


def _matte(frame: np.ndarray) -> np.ndarray:
    """Вырезать фон заливкой от краёв кадра.

    Заливка идёт по соседним пикселям с допуском: это проходит сквозь
    плавную тень на полу, но упирается в контур персонажа.
    """
    height, width = frame.shape[:2]
    border = np.concatenate(
        [
            frame[0:3].reshape(-1, 3),
            frame[-3:].reshape(-1, 3),
            frame[:, 0:3].reshape(-1, 3),
            frame[:, -3:].reshape(-1, 3),
        ]
    )
    background = np.median(border, axis=0)

    mask = np.zeros((height + 2, width + 2), np.uint8)
    tolerance = (FLOOD_TOLERANCE, FLOOD_TOLERANCE, FLOOD_TOLERANCE)
    flags = 4 | (1 << 8) | cv2.FLOODFILL_MASK_ONLY
    for seed_x, seed_y in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        cv2.floodFill(frame, mask, (seed_x, seed_y), 0, tolerance, tolerance, flags)

    filled = mask[1:-1, 1:-1]
    alpha = np.where(filled > 0, 0, 255).astype(np.uint8)
    # Убираем светлую кромку: эрозия на пиксель + мягкое сглаживание.
    alpha = cv2.erode(alpha, np.ones((3, 3), np.uint8), iterations=1)
    alpha = cv2.GaussianBlur(alpha.astype(np.float32), (3, 3), 0.7)
    alpha = np.clip(alpha, 0, 255).astype(np.uint8)

    # Остатки тени иногда выживают мелкими островками. Оставляем только
    # крупные связные детали персонажа, чтобы у ног не было белых точек.
    solid = (alpha > 40).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(solid, 8)
    if count > 1:
        min_area = max(64, int(height * width * 0.0002))
        keep = np.zeros(count, dtype=bool)
        keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= min_area
        alpha = np.where(keep[labels], alpha, 0).astype(np.uint8)

    # Деконтаминация: восстанавливаем цвет персонажа из смеси с фоном.
    normalized = (alpha.astype(np.float32) / 255.0)[..., None]
    color = (frame.astype(np.float32) - (1.0 - normalized) * background.astype(np.float32)) / np.maximum(
        normalized, 0.15
    )
    color = np.clip(color, 0, 255)
    return np.dstack([color, alpha]).astype(np.uint8)


def _blend(first: np.ndarray, second: np.ndarray, weight: float) -> np.ndarray:
    """Смешать два RGBA-кадра в премультиплицированном виде."""
    alpha_first = (first[..., 3:4].astype(np.float32) / 255.0) * weight
    alpha_second = (second[..., 3:4].astype(np.float32) / 255.0) * (1.0 - weight)
    color = first[..., :3].astype(np.float32) * alpha_first + second[..., :3].astype(np.float32) * alpha_second
    alpha = alpha_first + alpha_second
    color = color / np.maximum(alpha, 1.0 / 255.0)
    rgba = np.dstack([np.clip(color, 0, 255), np.clip(alpha * 255.0, 0, 255)])
    return rgba.astype(np.uint8)


def _seamless_loop(frames: list[np.ndarray], fade: int) -> list[np.ndarray]:
    """Склеить конец клипа с началом, чтобы цикл не дёргался."""
    total = len(frames)
    if total <= fade * 2:
        return frames
    keep = total - fade
    result: list[np.ndarray] = []
    for index in range(keep):
        if index < fade:
            weight = index / fade
            result.append(_blend(frames[index], frames[keep + index], weight))
        else:
            result.append(frames[index])
    return result


def _decode(clip: Path, frames_dir: Path, loop: bool = False) -> int:
    capture = cv2.VideoCapture(str(clip))
    if not capture.isOpened():
        raise SystemExit(f"Не удалось открыть {clip}")
    frames: list[np.ndarray] = []
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        frames.append(_matte(frame))
    capture.release()
    if loop:
        frames = _seamless_loop(frames, LOOP_FADE_FRAMES)
    for index, frame in enumerate(frames):
        cv2.imwrite(str(frames_dir / f"f{index:04d}.png"), frame)
    return len(frames)


def _encode(frames_dir: Path, output: Path, width: int, crf: int) -> None:
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-framerate",
        "24",
        "-i",
        str(frames_dir / "f%04d.png"),
        "-vf",
        f"format=yuva420p,scale={width}:-2",
        "-c:v",
        "libvpx-vp9",
        "-pix_fmt",
        "yuva420p",
        "-b:v",
        "0",
        "-crf",
        str(crf),
        "-deadline",
        "good",
        "-cpu-used",
        "2",
        "-row-mt",
        "1",
        "-auto-alt-ref",
        "0",
        "-metadata:s:v:0",
        "alpha_mode=1",
        "-an",
        str(output),
    ]
    subprocess.run(command, check=True)


def _poster(frames_dir: Path, output: Path, width: int) -> None:
    frame = cv2.imread(str(frames_dir / "f0000.png"), cv2.IMREAD_UNCHANGED)
    if frame is None:
        return
    height = round(frame.shape[0] * width / frame.shape[1])
    resized = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(output), resized)


def build(source: Path, out_dir: Path, width: int, crf: int) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lyci-assets-") as temporary:
        work = Path(temporary)
        clips = _find_clips(source, work)
        for state, clip in clips.items():
            frames_dir = work / state
            frames_dir.mkdir(parents=True, exist_ok=True)
            count = _decode(clip, frames_dir, loop=state in LOOPING_STATES)
            target = out_dir / f"{state}.webm"
            _encode(frames_dir, target, width, crf)
            if state == "idle":
                _poster(frames_dir, out_dir / "poster.png", width)
            size = target.stat().st_size / 1024 / 1024
            print(f"{state:5s}: {count:3d} кадров -> {target.name} ({size:.2f} МБ)")
    print(f"Готово: {out_dir}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Собрать прозрачные WebM для персонажа Lyci")
    parser.add_argument("--source", required=True, help="zip-архив экспорта ComfyUI или папка с vtuber/*.mp4")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="куда сложить webm")
    parser.add_argument("--width", type=int, default=432, help="ширина видео (по умолчанию 432)")
    parser.add_argument("--crf", type=int, default=32, help="качество VP9, меньше — лучше и тяжелее")
    args = parser.parse_args()

    if shutil.which("ffmpeg") is None:
        print("ffmpeg не найден в PATH", file=sys.stderr)
        return 1
    build(Path(args.source), Path(args.out), args.width, args.crf)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
