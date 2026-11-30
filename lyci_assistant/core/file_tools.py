# ============================================================
# Безопасная работа с файлами проекта (вайбкодинг)
# ============================================================

import logging
from core.requests import RequestCancelled, check_cancelled, recorded_action
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

from core.project_map import resolve_path_alias

logger = logging.getLogger("lucy.files")

# Колбэк: (действие, путь, превью) -> разрешено ли выполнить
ConfirmationCallback = Callable[[str, str, str], bool]

# Папки, в которые запрещена запись
BLOCKED_DIR_NAMES = {
    ".git",
    "venv",
    "__pycache__",
    "node_modules",
    ".cursor",
    ".idea",
    "chroma_db",
}

# Критичные входные файлы — нельзя затирать коротким «фрагментом»
PROTECTED_MIN_LINES = {
    "server.py": 100,
    "assistant.py": 100,
}

# Максимальный размер читаемого файла (1 МБ)
MAX_READ_BYTES = 1_048_576


def _protected_rewrite_blocked(path: Path, content: str) -> str | None:
    """Вернуть сообщение об ошибке, если перезапись опасна."""
    min_lines = PROTECTED_MIN_LINES.get(path.name)
    if min_lines is None:
        return None
    line_count = content.count("\n") + (1 if content.strip() else 0)
    if line_count < min_lines:
        return (
            f"Отказ: {path.name} — критичный файл. "
            f"Новое содержимое слишком короткое ({line_count} строк, минимум {min_lines}). "
            "Нельзя затирать целиком коротким фрагментом. Используй точечные правки."
        )
    return None


def default_confirmation(action: str, filepath: str, preview: str) -> bool:
    """Запрос подтверждения через консоль (для CLI / отладки)."""
    if not sys.stdin or not sys.stdin.isatty():
        # GUI-сборка без консоли: input() завис бы навсегда — отклоняем
        logger.warning("Подтверждение отклонено (нет консоли): %s %s", action, filepath)
        return False
    print(f"\n--- Люси хочет {action} ---")
    print(f"Файл: {filepath}")
    if preview:
        print("--- Превью ---")
        print(preview[:2000])
        if len(preview) > 2000:
            print(f"... (ещё {len(preview) - 2000} символов)")
    try:
        answer = input("Применить? [y/n]: ").strip().lower()
    except (EOFError, OSError):
        return False
    return answer in ("y", "yes", "д", "да")


class FileManager:
    """Чтение и запись файлов только внутри корня проекта."""

    def __init__(
        self,
        project_root: Path,
        confirm_callback: ConfirmationCallback | None = None,
    ):
        self.project_root = project_root.resolve()
        self.confirm_callback = confirm_callback or default_confirmation

    def _resolve_safe_path(self, filepath: str) -> Path:
        """Проверяет путь: только внутри project_root, без .. и запрещённых папок."""
        if not filepath or not str(filepath).strip():
            raise ValueError("Путь к файлу не указан")

        filepath = resolve_path_alias(filepath)
        candidate = Path(filepath)
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            resolved = (self.project_root / candidate).resolve()

        # Защита от выхода за пределы проекта (../ и т.п.)
        try:
            resolved.relative_to(self.project_root)
        except ValueError as error:
            raise PermissionError(
                f"Путь вне проекта: {resolved} (корень: {self.project_root})"
            ) from error

        # Запрет записи в системные / служебные каталоги
        for part in resolved.relative_to(self.project_root).parts:
            if part in BLOCKED_DIR_NAMES:
                raise PermissionError(f"Запрещённый каталог: {part}")

        return resolved

    def _preview_content(self, content: str, limit: int = 1200) -> str:
        if len(content) <= limit:
            return content
        return content[:limit] + f"\n... (+{len(content) - limit} символов)"

    def _make_backup(self, path: Path) -> Path:
        """Создаёт резервную копию: main.py -> main.py.bak"""
        backup_path = Path(f"{path}.bak")
        shutil.copy2(path, backup_path)
        logger.info("Бэкап: %s", backup_path)
        return backup_path

    def _request_confirmation(
        self,
        action: str,
        path: Path,
        preview: str,
        *,
        require_confirmation: bool,
    ) -> bool:
        check_cancelled()
        if not require_confirmation:
            return True
        try:
            allowed = self.confirm_callback(action, str(path), preview)
            check_cancelled()
            return allowed
        except RequestCancelled:
            raise
        except Exception as error:
            logger.error("Ошибка запроса подтверждения: %s", error)
            return False

    def read_file(self, filepath: str) -> dict:
        """Прочитать файл проекта (без подтверждения)."""
        try:
            path = self._resolve_safe_path(filepath)
            if not path.exists():
                return {"ok": False, "message": f"Файл не найден: {path}"}
            if not path.is_file():
                return {"ok": False, "message": f"Это не файл: {path}"}
            if path.stat().st_size > MAX_READ_BYTES:
                return {
                    "ok": False,
                    "message": f"Файл слишком большой (>{MAX_READ_BYTES} байт): {path}",
                }
            content = path.read_text(encoding="utf-8", errors="replace")
            return {"ok": True, "path": str(path), "content": content}
        except PermissionError as error:
            return {"ok": False, "message": str(error)}
        except OSError as error:
            return {"ok": False, "message": f"Ошибка чтения: {error}"}

    @recorded_action("file.create_file")
    def create_file(
        self,
        filepath: str,
        content: str,
        *,
        require_confirmation: bool = True,
    ) -> dict:
        """Создать новый файл (не перезаписывает существующий)."""
        try:
            path = self._resolve_safe_path(filepath)
            if path.exists():
                return {
                    "ok": False,
                    "message": f"Файл уже существует: {path}. Используй rewrite_project_file.",
                }

            preview = self._preview_content(content)
            if not self._request_confirmation(
                "создать файл",
                path,
                preview,
                require_confirmation=require_confirmation,
            ):
                return {"ok": False, "message": "Пользователь отменил создание файла."}

            path.parent.mkdir(parents=True, exist_ok=True)
            check_cancelled()
            path.write_text(content, encoding="utf-8")
            return {"ok": True, "message": f"Файл создан: {path}"}
        except PermissionError as error:
            return {"ok": False, "message": str(error)}
        except OSError as error:
            return {"ok": False, "message": f"Ошибка записи: {error}"}

    @recorded_action("file.write_file")
    def write_file(
        self,
        filepath: str,
        content: str,
        *,
        require_confirmation: bool = True,
    ) -> dict:
        """Полностью перезаписать существующий файл (с бэкапом)."""
        try:
            path = self._resolve_safe_path(filepath)
            if not path.exists():
                return {
                    "ok": False,
                    "message": f"Файл не найден: {path}. Используй create_project_file.",
                }
            if not path.is_file():
                return {"ok": False, "message": f"Это не файл: {path}"}

            blocked = _protected_rewrite_blocked(path, content)
            if blocked:
                return {"ok": False, "message": blocked}

            preview = self._preview_content(content)
            if not self._request_confirmation(
                "перезаписать файл",
                path,
                preview,
                require_confirmation=require_confirmation,
            ):
                return {"ok": False, "message": "Пользователь отменил перезапись файла."}

            check_cancelled()
            self._make_backup(path)
            path.write_text(content, encoding="utf-8")
            return {"ok": True, "message": f"Файл перезаписан: {path}"}
        except PermissionError as error:
            return {"ok": False, "message": str(error)}
        except OSError as error:
            return {"ok": False, "message": f"Ошибка записи: {error}"}

    @recorded_action("file.append_to_file")
    def append_to_file(
        self,
        filepath: str,
        content: str,
        *,
        require_confirmation: bool = True,
    ) -> dict:
        """Добавить текст в конец существующего файла (с бэкапом)."""
        try:
            path = self._resolve_safe_path(filepath)
            if not path.exists():
                return {
                    "ok": False,
                    "message": f"Файл не найден: {path}. Используй create_project_file.",
                }
            if not path.is_file():
                return {"ok": False, "message": f"Это не файл: {path}"}

            preview = self._preview_content(content)
            if not self._request_confirmation(
                "дописать в файл",
                path,
                preview,
                require_confirmation=require_confirmation,
            ):
                return {"ok": False, "message": "Пользователь отменил дописывание в файл."}

            check_cancelled()
            self._make_backup(path)
            with open(path, "a", encoding="utf-8") as file:
                file.write(content)
            return {"ok": True, "message": f"Текст добавлен в: {path}"}
        except PermissionError as error:
            return {"ok": False, "message": str(error)}
        except OSError as error:
            return {"ok": False, "message": f"Ошибка записи: {error}"}
