# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller-spec для единого бэкенда Lyci 2.0.

Собирается `--onedir`: рядом с lyci-server.exe лежит папка _internal.
config.json, секреты, диалоги, логи и модели НЕ упаковываются —
они копируются в ресурсы отдельным сценарием `build_exe.py`.
"""
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.dirname(os.path.abspath(SPEC))
LYCA = os.path.join(ROOT, "lyci_assistant")
PA_SRC = os.path.join(ROOT, "proactive_assistant", "src")

# collect_submodules импортирует пакет «как есть» — кладём корень
# репозитория и src OODA-движка в sys.path, чтобы импорт нашёлся.
for _p in (ROOT, LYCA, PA_SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Динамические импорты: PyInstaller не видит их статическим анализом.
hiddenimports = [
    # Мост к графу знаний (импортируется внутри MemoryBridge).
    *collect_submodules("memory_system"),
    # Проактивный OODA-движок (импортируется внутри ProactiveBridge).
    *collect_submodules("assistant"),
    # Локальная модель голоса.
    "xtts_engine",
    "xtts_download",
    "TTS",
    "TTS.api",
    "TTS.utils.synthesizer",
    *collect_submodules("TTS", on_error="warn"),
    *collect_submodules("ko_speech_tools"),
    # RAG / эмбеддинги (могут включаться через настройки).
    "chromadb",
    "sentence_transformers",
    "transformers",
    "huggingface_hub",
    "torch",
    "torchaudio",
    # LLM-провайдеры.
    "gigachat",
    "openai",
    "edge_tts",
    # Микрофон и звук.
    "pyaudio",
    "pygame",
    "pygame.mixer",
    "sounddevice",
    "silero_vad",
    "silero_vad.data",
    "librosa",
    "soundfile",
    # Realtime: зрение.
    "mss",
    "winocr",
    "rapidocr_onnxruntime",
    "onnxruntime",
    "PIL.Image",
    "psutil",
    # OODA-инфраструктура.
    "apscheduler",
    "asyncpg",
    "yaml",
    "httpx",
    # uvicorn с extras: протоколы подключаются динамически.
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "websockets",
]
# Убираем дубликаты, сохраняя порядок.
hiddenimports = list(dict.fromkeys(hiddenimports))

from build_exe import extra_runtime_files

runtime_data, runtime_binaries = extra_runtime_files()

a = Analysis(
    [os.path.join(LYCA, "server.py")],
    pathex=[ROOT, LYCA, PA_SRC],
    binaries=runtime_binaries,
    datas=runtime_data + collect_data_files("TTS") + collect_data_files("ko_speech_tools"),
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={"matplotlib": {"backends": ["Agg"]}},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "tkinter",
        "PySide6",
        "customtkinter",
    ],
    noarchive=False,
    # Coqui lists configurations on disk; inflect/typeguard inspects source.
    module_collection_mode={"TTS": "pyz+py", "inflect": "pyz+py"},
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="lyci-server",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="lyci-server",
)
