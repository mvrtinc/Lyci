"""Сборка backend, установщика и portable Lyci с локальной моделью речи.

python build_exe.py — полный цикл. Отдельные шаги доступны через
--prepare, --pyinstaller, --tauri, --portable.
Portable содержит модель XTTS, установщик содержит приложение без модели.
Ключи, память, пользовательские сценарии и диалоги не распространяются.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parent
BACKEND_RES = ROOT / "ui/src-tauri/resources/runtime"
VOICES_RES = ROOT / "ui/src-tauri/resources/voices"
SIDECAR_DIST = ROOT / "dist/lyci-server"
RELEASE = ROOT / "ui/src-tauri/target/release"


def log(message: str) -> None:
    print(f"[Lyci Build] {message}", flush=True)


def remove_generated(path: Path) -> None:
    """Удалять только заранее известные каталоги с результатами сборки."""
    allowed = {BACKEND_RES / name for name in
               ("_internal", "models", "databases", "dialogues", "logs", "ui")}
    allowed.add(ROOT / "dist/Lyci")
    allowed.add(VOICES_RES)
    resolved = path.resolve()
    if resolved not in {item.resolve() for item in allowed} or not resolved.is_relative_to(ROOT.resolve()):
        raise ValueError(f"Каталог не является результатом сборки: {path}")
    if path.is_symlink():
        raise ValueError(f"Вместо каталога сборки обнаружена ссылка: {path}")
    if path.exists():
        shutil.rmtree(path)


def sync_dir(source: Path, target: Path) -> None:
    """Сверять содержимое файлов, а не суммарный размер каталога."""
    if not source.is_dir():
        raise FileNotFoundError(source)
    target.mkdir(parents=True, exist_ok=True)
    for entry in source.iterdir():
        destination = target / entry.name
        if entry.is_dir():
            sync_dir(entry, destination)
        elif not destination.exists() or not _same_contents(entry, destination):
            shutil.copy2(entry, destination)


def _same_contents(source: Path, target: Path) -> bool:
    if source.stat().st_size != target.stat().st_size:
        return False
    # Large model/DLL trees need larger reads than filecmp's 8 KiB buffer.
    # Do not cache by size/mtime: rebuilt files can preserve both.
    with source.open("rb") as left, target.open("rb") as right:
        while True:
            block = left.read(1024 * 1024)
            if block != right.read(1024 * 1024):
                return False
            if not block:
                return True


def extra_runtime_files() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Зависимости, которые torch.hub и TorchCodec загружают по имени файла."""
    from importlib.metadata import PackageNotFoundError
    from importlib.util import find_spec
    from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata

    # torch.hub executes Silero's external Python code. Its imports are invisible
    # to static analysis; ship these pure Python packages as runtime source files.
    datas = collect_data_files("omegaconf", include_py_files=True)
    datas += collect_data_files("antlr4", include_py_files=True)
    # load_silero_vad uses importlib.resources on this package at runtime.
    datas += collect_data_files("silero_vad", includes=["data/*"], include_py_files=True)
    datas += copy_metadata("omegaconf") + copy_metadata("antlr4-python3-runtime")
    try:
        datas += copy_metadata("torchcodec")
    except PackageNotFoundError:
        return datas, []
    binaries = collect_dynamic_libs("torchcodec")
    spec = find_spec("torchcodec")
    if spec is None or spec.origin is None:
        raise RuntimeError("Установлен TorchCodec без Python-модуля")
    # The loader searches for these by filename; they are not Python imports.
    directory = Path(spec.origin).parent
    binaries += [(str(path), "torchcodec") for path in directory.glob("*.pyd")]
    return datas, binaries


def copy_extra_runtime(target: Path) -> None:
    """Дополнить готовый onedir: те же файлы входят в полную сборку .spec."""
    if not (target / "lyci-server.exe").is_file():
        raise FileNotFoundError(target / "lyci-server.exe")
    datas, binaries = extra_runtime_files()
    for source, relative in (*datas, *binaries):
        relative_path = Path(relative)
        if relative_path.is_absolute() or ".." in relative_path.parts:
            raise ValueError(f"Некорректный путь ресурса: {relative}")
        destination = target / "_internal" / relative_path
        source_path = Path(source)
        if source_path.is_dir():
            sync_dir(source_path, destination)
        else:
            destination.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, destination / source_path.name)


def stage_runtime() -> None:
    for target in (SIDECAR_DIST, BACKEND_RES):
        copy_extra_runtime(target)
    log("Динамические зависимости озвучки и эмбеддингов добавлены в backend")


def prepare() -> None:
    BACKEND_RES.mkdir(parents=True, exist_ok=True)
    # Старый build_exe копировал живую память и модели в ресурсы NSIS.
    for name in ("models", "databases", "dialogues", "logs"):
        remove_generated(BACKEND_RES / name)
    # Не читаем config.json разработчика: даже зашифрованные ключи
    # не должны попадать в дистрибутив.
    (BACKEND_RES / "config.json").write_text('{"tts_engine": "edge"}\n', encoding="utf-8")
    settings = BACKEND_RES / "config/settings.yaml"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings_data = yaml.safe_load((ROOT / "proactive_assistant/config/settings.yaml").read_text(encoding="utf-8"))
    settings_data["database"] = {"dsn": ""}
    settings.write_text(yaml.safe_dump(settings_data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    # Voice references are personal inputs, not redistributable app resources.
    # Clear leftovers from older builders without changing ROOT/voices.
    remove_generated(VOICES_RES)
    VOICES_RES.mkdir(parents=True, exist_ok=True)
    log("Подготовлены ресурсы без пользовательских данных и ключей")


def pyinstaller() -> None:
    subprocess.run([sys.executable, "-X", "utf8", "-m", "PyInstaller",
                    "--noconfirm", "lyci.spec"], cwd=ROOT, check=True)
    if not (SIDECAR_DIST / "lyci-server.exe").is_file():
        raise RuntimeError("PyInstaller не создал lyci-server.exe")
    sync_dir(SIDECAR_DIST, BACKEND_RES)
    log("Backend собран")


def msvc_environment() -> dict[str, str]:
    program_files = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    vcvars = program_files / "Microsoft Visual Studio/2022/BuildTools/VC/Auxiliary/Build/vcvars64.bat"
    if not vcvars.is_file():
        vswhere = program_files / "Microsoft Visual Studio/Installer/vswhere.exe"
        result = subprocess.run([str(vswhere), "-latest", "-products", "*", "-requires",
                                 "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                                 "-property", "installationPath"], check=True,
                                capture_output=True, text=True)
        vcvars = Path(result.stdout.strip()) / "VC/Auxiliary/Build/vcvars64.bat"
    if not vcvars.is_file():
        raise FileNotFoundError("Не найдены Visual Studio Build Tools с C++")
    result = subprocess.run(f'cmd.exe /d /s /c "call "{vcvars}" >nul && set"',
                            capture_output=True, text=True, errors="replace", check=True)
    env = os.environ.copy()
    for line in result.stdout.splitlines():
        key, separator, value = line.partition("=")
        if key and separator:
            env[key] = value
    linker = shutil.which("link.exe", path=env.get("Path", env.get("PATH", "")))
    if not linker:
        raise RuntimeError("Не найден MSVC link.exe")
    env["CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER"] = linker
    return env


def tauri() -> None:
    verify_public_voices()
    npm = shutil.which("npm")
    if not npm:
        raise FileNotFoundError("Не найден Node.js/npm")
    if not (ROOT / "ui/node_modules/.package-lock.json").exists():
        subprocess.run([npm, "--prefix", "ui", "ci"], cwd=ROOT, check=True)
    subprocess.run([npm, "--prefix", "ui", "run", "tauri", "build"],
                   cwd=ROOT, env=msvc_environment(), check=True)
    log("Собраны Tauri и установщик NSIS")


def verify_public_voices() -> None:
    audio = {".wav", ".mp3", ".flac", ".ogg", ".m4a"}
    if any(path.is_file() and path.suffix.lower() in audio for path in VOICES_RES.rglob("*")):
        raise RuntimeError("В ресурсах остались личные образцы голоса. Выполните --prepare перед сборкой.")


def portable() -> None:
    verify_public_voices()
    destination = ROOT / "dist/Lyci"
    executable = RELEASE / "lyci-desktop.exe"
    if not executable.is_file():
        raise FileNotFoundError(executable)
    remove_generated(destination)
    destination.mkdir(parents=True)
    shutil.copy2(executable, destination / "Lyci.exe")
    sync_dir(BACKEND_RES, destination / "backend")
    if VOICES_RES.is_dir():
        sync_dir(VOICES_RES, destination / "voices")
    if (ROOT / "models").is_dir():
        sync_dir(ROOT / "models", destination / "backend/models")
        # XTTS needs the user's own reference recording; keep the safe default
        # until they configure that voice in their private profile.
    log(f"Portable готов: {destination / 'Lyci.exe'}")


def stage_ui() -> None:
    source = ROOT / "ui/dist"
    if not (source / "index.html").is_file():
        raise FileNotFoundError("Сначала выполните npm --prefix ui run build")
    remove_generated(BACKEND_RES / "ui")
    sync_dir(source, BACKEND_RES / "ui")
    log("Веб-интерфейс добавлен в backend")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for step in ("prepare", "pyinstaller", "tauri", "portable", "stage-ui", "stage-runtime"):
        parser.add_argument(f"--{step}", action="store_true")
    args = parser.parse_args()
    if args.stage_ui:
        stage_ui()
    if args.stage_runtime:
        stage_runtime()
    all_steps = not any(vars(args).values())
    for step in (prepare, pyinstaller, tauri, portable):
        if all_steps or getattr(args, step.__name__):
            step()


if __name__ == "__main__":
    main()
