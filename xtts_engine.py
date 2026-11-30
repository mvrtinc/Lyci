# ============================================================
# XTTS v2 — клонирование голоса по образцу
# ============================================================

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import librosa
import numpy as np
import soundfile as sf

XTTS_MODEL = "tts_models/multilingual/multi-dataset/xtts_v2"
SPEAKER_ID = "lyci_cloned_voice"
MIN_DURATION_SEC = 3
MAX_DURATION_SEC = 30
TARGET_SAMPLE_RATE = 22050

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

LOCAL_MODEL_DIR = os.path.join(BASE_DIR, "models", "xtts_v2")
if getattr(sys, "frozen", False) and not all(
    os.path.isfile(os.path.join(LOCAL_MODEL_DIR, name)) for name in ("model.pth", "config.json")
):
    profile = os.getenv("LYCI_DATA_DIR") or os.path.join(
        os.getenv("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local"), "Lyci", "profile",
    )
    LOCAL_MODEL_DIR = os.path.join(profile, "models", "xtts_v2")

_lock = threading.Lock()
_tts_model = None
_xtts_audio_patched = False


def _patch_xtts_audio_loading() -> None:
    """
    Обход torchcodec на Windows: XTTS по умолчанию читает WAV через
    torchaudio.load(), который требует сломанный libtorchcodec.
    """
    global _xtts_audio_patched
    if _xtts_audio_patched:
        return

    import torch
    import torchaudio
    from TTS.tts.models import xtts as xtts_module

    def load_audio_safe(audiopath, sampling_rate):
        data, sr = sf.read(audiopath, dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        audio = torch.from_numpy(data).unsqueeze(0)
        if sr != sampling_rate:
            audio = torchaudio.functional.resample(audio, sr, sampling_rate)
        return audio.clamp(-1, 1)

    xtts_module.load_audio = load_audio_safe
    _xtts_audio_patched = True


def get_device() -> str:
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


def get_local_model_paths() -> tuple[str, str] | tuple[None, None]:
    model_pth = os.path.join(LOCAL_MODEL_DIR, "model.pth")
    config_json = os.path.join(LOCAL_MODEL_DIR, "config.json")
    if os.path.isfile(model_pth) and os.path.isfile(config_json):
        return model_pth, config_json
    return None, None


def is_model_on_disk() -> bool:
    """Проверяет, есть ли модель в папке проекта models/xtts_v2."""
    model_pth, config_json = get_local_model_paths()
    return model_pth is not None


def is_model_in_memory() -> bool:
    return _tts_model is not None


def get_model_status_text() -> str:
    if is_model_in_memory():
        return "✓ Модель в памяти — можно озвучивать"
    if is_model_on_disk():
        return "✓ Модель в папке models/xtts_v2 — нажмите «Загрузить в память»"
    return "Модель не установлена — запустите install_xtts.bat"


def get_reference_path(base_dir: str) -> str:
    voices_dir = os.path.join(base_dir, "voices")
    os.makedirs(voices_dir, exist_ok=True)
    return os.path.join(voices_dir, "reference.wav")


def _load_with_ffmpeg(source_path: str) -> tuple[np.ndarray, int]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg не найден")

    fd, temp_wav = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        result = subprocess.run(
            [
                ffmpeg, "-y", "-i", source_path,
                "-ac", "1", "-ar", str(TARGET_SAMPLE_RATE),
                "-t", str(MAX_DURATION_SEC), temp_wav,
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr[-300:] if result.stderr else "ffmpeg error")

        data, sample_rate = sf.read(temp_wav, dtype="float32")
        if data.ndim > 1:
            data = np.mean(data, axis=1)
        return data, sample_rate
    finally:
        if os.path.exists(temp_wav):
            os.remove(temp_wav)


def _load_audio(source_path: str, on_status=None) -> tuple[np.ndarray, int]:
    ext = os.path.splitext(source_path)[1].lower()

    if ext == ".wav":
        if on_status:
            on_status("Читаю WAV-файл...")
        data, sample_rate = sf.read(source_path, dtype="float32")
        if data.ndim > 1:
            data = np.mean(data, axis=1)
        return data, sample_rate

    if shutil.which("ffmpeg"):
        if on_status:
            on_status("Конвертирую через ffmpeg...")
        return _load_with_ffmpeg(source_path)

    if on_status:
        on_status("Читаю MP3 (librosa)...")
    data, sample_rate = librosa.load(
        source_path, sr=TARGET_SAMPLE_RATE, mono=True, duration=MAX_DURATION_SEC,
    )
    return data.astype(np.float32), sample_rate


def process_reference_audio(source_path: str, target_wav: str, on_status=None) -> str:
    if on_status:
        on_status("Загрузка аудиофайла...")

    data, sample_rate = _load_audio(source_path, on_status)

    if sample_rate != TARGET_SAMPLE_RATE:
        if on_status:
            on_status("Изменение частоты дискретизации...")
        data = librosa.resample(data, orig_sr=sample_rate, target_sr=TARGET_SAMPLE_RATE)

    duration_sec = len(data) / TARGET_SAMPLE_RATE
    if duration_sec < MIN_DURATION_SEC:
        raise ValueError(
            f"Запись слишком короткая ({duration_sec:.1f} сек). "
            f"Нужно минимум {MIN_DURATION_SEC} секунды чистой речи."
        )

    max_samples = TARGET_SAMPLE_RATE * MAX_DURATION_SEC
    if len(data) > max_samples:
        data = data[:max_samples]

    if on_status:
        on_status("Сохранение образца голоса...")

    sf.write(target_wav, data, TARGET_SAMPLE_RATE)
    return target_wav


def download_xtts_model(on_status=None) -> None:
    """Скачивает модель в models/xtts_v2 через Hugging Face."""
    if is_model_on_disk():
        if on_status:
            on_status("Модель уже в папке models/xtts_v2 ✓")
        return

    from xtts_download import download_xtts_files

    start = time.time()
    download_xtts_files(LOCAL_MODEL_DIR, on_status=on_status)
    elapsed = int(time.time() - start)

    if not is_model_on_disk():
        raise RuntimeError(
            "Скачивание не удалось. Запустите: python install_xtts.py\n"
            "Если ошибка про proxy — отключите VPN и повторите."
        )

    if on_status:
        on_status(f"Скачано за {elapsed // 60}:{elapsed % 60:02d} ✓")


def create_xtts_from_dir(model_dir: str):
    """Создаёт TTS-объект из папки models/xtts_v2 (правильный способ для XTTS)."""
    _patch_xtts_audio_loading()

    from TTS.api import TTS
    from TTS.utils.synthesizer import Synthesizer

    device = get_device()
    use_cuda = device == "cuda"

    tts = TTS(model_name="", progress_bar=False, gpu=False)
    tts.synthesizer = Synthesizer(model_dir=model_dir, use_cuda=use_cuda)
    tts.config = tts.synthesizer.tts_config
    tts.model_name = XTTS_MODEL
    if use_cuda:
        tts.to("cuda")
    return tts


def load_xtts_model_to_memory(on_status=None):
    """Загружает модель из models/xtts_v2 в память."""
    global _tts_model
    with _lock:
        if _tts_model is not None:
            if on_status:
                on_status("Модель уже в памяти")
            return _tts_model

        if not is_model_on_disk():
            raise RuntimeError(
                "Модель не найдена.\n"
                "Запустите в терминале: python install_xtts.py\n"
                "или дважды кликните install_xtts.bat"
            )

        if on_status:
            on_status("Загрузка модели в память (1–5 мин на CPU)...")

        start = time.time()
        _tts_model = create_xtts_from_dir(LOCAL_MODEL_DIR)
        elapsed = int(time.time() - start)

        if on_status:
            on_status(f"Модель готова ({elapsed // 60}:{elapsed % 60:02d})")
        return _tts_model


def preload_xtts_model(on_status=None) -> None:
    download_xtts_model(on_status)
    load_xtts_model_to_memory(on_status)


def require_xtts_model(on_status=None):
    if _tts_model is None:
        raise RuntimeError(
            "Модель XTTS не загружена в память.\n"
            "Сначала установите (install_xtts.bat) и нажмите «Загрузить в память»."
        )
    return _tts_model


def synthesize_to_file(
    text: str,
    reference_wav: str,
    language: str = "ru",
    on_status=None,
) -> str:
    if not os.path.exists(reference_wav):
        raise FileNotFoundError(
            "Образец голоса не найден. Загрузите MP3 во вкладке «Голос XTTS»."
        )

    model = require_xtts_model(on_status)
    fd, out_path = tempfile.mkstemp(suffix=".wav")
    os.close(fd)

    if on_status:
        on_status("Синтез речи (15–60 сек на CPU)...")

    with _lock:
        model.tts_to_file(
            text=text,
            file_path=out_path,
            speaker_wav=reference_wav,
            speaker=SPEAKER_ID,
            language=language,
        )

    return out_path


def preview_voice(reference_wav: str, language: str = "ru", on_status=None) -> str:
    return synthesize_to_file(
        "Привет! Это тест клонированного голоса.",
        reference_wav,
        language=language,
        on_status=on_status,
    )
