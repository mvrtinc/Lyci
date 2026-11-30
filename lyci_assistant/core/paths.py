"""Ресурсы приложения отделены от записываемого профиля пользователя."""
import json
import os
import shutil
import sys
import tempfile
import logging
from pathlib import Path
from memory_system.storage.json_file import write_json


def profile_dir(resource_dir: Path) -> Path:
    override = os.getenv("LYCI_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        local = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local")
        return local / "Lyci" / "profile"
    return resource_dir


def migrate_legacy_profile(resource_dir: Path, destination: Path) -> None:
    """Копировать старые данные один раз, сохраняя исходный профиль."""
    if resource_dir.resolve() == destination.resolve():
        return
    destination.mkdir(parents=True, exist_ok=True)
    sources = [(resource_dir / name, destination / name)
               for name in ("databases", "dialogues", "chroma_db")]
    sources.append((resource_dir / "_internal/memory_system/data", destination / "memory_system/data"))
    for source, target in sources:
        if source.is_dir() and not target.exists():
            with tempfile.TemporaryDirectory(dir=destination, prefix="migration-") as tmp:
                staged = Path(tmp) / "data"
                shutil.copytree(source, staged)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    staged.rename(target)
                except FileExistsError:
                    pass  # Другой экземпляр уже завершил перенос.
    config = destination / "config.json"
    legacy = resource_dir / "config.json"
    if legacy.is_file() and not config.exists():
        try:
            data = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logging.getLogger("lucy.paths").warning("Не удалось прочитать старый config.json")
            return
        if not isinstance(data, dict):
            return
        for key in ("base_dir", "log_file", "chroma_db_dir", "scenarios_path", "system_aliases_path"):
            data.pop(key, None)
        write_json(config, data)
