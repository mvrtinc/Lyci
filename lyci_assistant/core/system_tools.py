# ============================================================
# Системные команды ПК: URL, приложения, файлы
# ============================================================

from __future__ import annotations

import json
import hashlib
import logging
from core.requests import RequestCancelled, check_cancelled, recorded_action
import os
import shutil
import subprocess
import webbrowser
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger("lucy.system")

ConfirmationCallback = Callable[[str, str, str], bool]

DEFAULT_ALIASES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "ютуб": "https://www.youtube.com",
    "ютюб": "https://www.youtube.com",
    "google": "https://www.google.com",
    "гугл": "https://www.google.com",
    "chrome": "chrome",
    "edge": "msedge",
    "firefox": "firefox",
    "discord": "discord",
    "telegram": "telegram",
    "spotify": "spotify",
    "explorer": "explorer",
    "notepad": "notepad",
    "calc": "calc",
    "калькулятор": "calc",
    "paint": "mspaint",
}

PROTECTED_DIR_PARTS = (
    "windows",
    "system32",
    "syswow64",
    "program files",
    "program files (x86)",
    "programdata",
)

PROTECTED_EXE_NAMES = {
    "regedit",
    "regedit.exe",
    "diskpart",
    "diskpart.exe",
    "format",
    "format.com",
    "bcdedit",
    "bcdedit.exe",
    "shutdown",
    "shutdown.exe",
    "sfc",
    "sfc.exe",
    "chkdsk",
    "chkdsk.exe",
    "takeown",
    "takeown.exe",
    "icacls",
    "icacls.exe",
    "netsh",
    "netsh.exe",
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "cmd",
    "cmd.exe",
    "msiexec",
    "msiexec.exe",
    "taskkill",
    "taskkill.exe",
}


def default_aliases_path(base_dir: Path) -> Path:
    return base_dir / "databases" / "system_aliases.json"


def load_aliases(path: Path) -> dict[str, str]:
    aliases = dict(DEFAULT_ALIASES)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key, value in data.items():
                    if key and value:
                        aliases[str(key).strip().lower()] = str(value).strip()
        except (json.JSONDecodeError, OSError) as error:
            logger.warning("Не удалось загрузить алиасы: %s", error)
    return aliases


def save_aliases(path: Path, aliases: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(aliases, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def normalize_key(text: str) -> str:
    return text.strip().lower().replace("ё", "е")


_CHROME_RELATIVE = Path("Google") / "Chrome" / "Application" / "chrome.exe"


def chrome_candidates() -> list[Path]:
    """Стандартные места установки Chrome (для открытия ссылок именно в нём)."""
    roots: list[Path] = []
    for variable, default in (
        ("PROGRAMFILES", r"C:\Program Files"),
        ("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        ("LOCALAPPDATA", ""),
    ):
        root = os.environ.get(variable) or default
        if root:
            roots.append(Path(root))
    # LOCALAPPDATA может быть не задан в урезанном окружении
    roots.append(Path.home() / "AppData" / "Local")
    seen: set[str] = set()
    result: list[Path] = []
    for root in roots:
        candidate = root / _CHROME_RELATIVE
        key = str(candidate).lower()
        if key not in seen:
            seen.add(key)
            result.append(candidate)
    return result


def find_chrome() -> Path | None:
    """Путь к chrome.exe или None, если браузер не установлен."""
    return next((path for path in chrome_candidates() if path.is_file()), None)


class SystemController:
    """Запуск приложений, URL и операции с файлами пользователя."""

    def __init__(
        self,
        aliases_path: Path,
        *,
        confirm_callback: ConfirmationCallback | None = None,
    ):
        self.aliases_path = aliases_path
        self.aliases = load_aliases(aliases_path)
        self.confirm_callback = confirm_callback
        from core.task_files import TextFiles
        self.text_files = TextFiles(self)

    def reload_aliases(self) -> None:
        self.aliases = load_aliases(self.aliases_path)

    def _is_url(self, target: str) -> bool:
        return "://" in target.lower()

    def _open_protocol_or_url(self, target: str) -> str:
        """http(s) — в Chrome (fallback — браузер по умолчанию), прочее — Windows."""
        lower = target.lower()
        if lower.startswith("http://") or lower.startswith("https://"):
            return self._open_in_browser(target)
        os.startfile(target)  # noqa: S606
        return "system"

    def _open_in_browser(self, url: str) -> str:
        """Открыть ссылку в Chrome; если его нет — в системном браузере."""
        chrome = find_chrome()
        if chrome is not None:
            subprocess.Popen(  # noqa: S603
                [str(chrome), url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return "chrome"
        logger.info("Chrome не найден — открываю в браузере по умолчанию")
        webbrowser.open(url)
        return "default"

    def _resolve_alias(self, target: str) -> str:
        key = normalize_key(target)
        if key in self.aliases:
            return self.aliases[key]
        # частичное совпадение ключа
        for alias, value in self.aliases.items():
            if alias in key or key in alias:
                return value
        return target.strip()

    def _path_is_protected(self, path: Path) -> bool:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        parts_lower = [part.lower() for part in resolved.parts]
        joined = "\\".join(parts_lower)
        for blocked in PROTECTED_DIR_PARTS:
            if blocked in parts_lower or f"\\{blocked}\\" in f"\\{joined}\\":
                return True
        name = resolved.name.lower()
        if name in PROTECTED_EXE_NAMES:
            return True
        return False

    def _target_is_protected(self, target: str) -> bool:
        if self._is_url(target):
            return False
        name = Path(target).name.lower()
        stem = Path(target).stem.lower()
        if name in PROTECTED_EXE_NAMES or stem in PROTECTED_EXE_NAMES:
            return True
        # абсолютный путь к системной папке
        try:
            path = Path(target)
            if path.is_absolute() and self._path_is_protected(path):
                return True
        except Exception:
            pass
        return False

    def _confirm_system(self, action: str, target: str) -> bool:
        preview = (
            f"Цель: {target}\n\n"
            "Это системная программа или системный путь. "
            "Подтверди выполнение вручную."
        )
        if self.confirm_callback:
            try:
                allowed = bool(self.confirm_callback(action, target, preview))
                check_cancelled()
                return allowed
            except RequestCancelled:
                raise
            except Exception as error:
                logger.error("Ошибка подтверждения: %s", error)
                return False
        logger.warning("Системное действие отклонено (нет GUI-подтверждения): %s %s", action, target)
        return False

    def _confirm_destructive(self, action: str, target: str) -> bool:
        """Необратимые операции (удаление, перенос) требуют подтверждения всегда."""
        preview = (
            f"Цель: {target}\n\n"
            f"Действие «{action}» необратимо. Подтверди вручную."
        )
        if self.confirm_callback:
            try:
                allowed = bool(self.confirm_callback(action, target, preview))
                check_cancelled()
                return allowed
            except RequestCancelled:
                raise
            except Exception as error:
                logger.error("Ошибка подтверждения: %s", error)
                return False
        logger.warning("Действие отклонено (нет GUI-подтверждения): %s %s", action, target)
        return False

    @recorded_action("system.open_url")
    def open_url(self, url: str) -> dict:
        check_cancelled()
        raw = (url or "").strip()
        if not raw:
            return {"ok": False, "message": "URL не указан"}
        resolved = self._resolve_alias(raw)
        if not self._is_url(resolved):
            return self.launch_app(resolved)
        try:
            browser = self._open_protocol_or_url(resolved)
            label = "Chrome" if browser == "chrome" else "браузере"
            return {
                "ok": True,
                "message": f"Открыла в {label}: {resolved}",
                "url": resolved,
                "browser": browser,
            }
        except Exception as error:
            return {"ok": False, "message": f"Не удалось открыть URL: {error}"}

    @recorded_action("system.launch_app")
    def launch_app(self, target: str) -> dict:
        check_cancelled()
        raw = (target or "").strip()
        if not raw:
            return {"ok": False, "message": "Цель запуска не указана"}
        resolved = self._resolve_alias(raw)
        if self._is_url(resolved):
            return self.open_url(resolved)

        if self._target_is_protected(resolved):
            if not self._confirm_system("запустить системную программу", resolved):
                return {
                    "ok": False,
                    "message": (
                        f"Это системная программа ({resolved}). "
                        "Запуск отклонён без подтверждения."
                    ),
                }

        check_cancelled()
        try:
            path = Path(os.path.expandvars(os.path.expanduser(resolved)))
            if path.exists():
                os.startfile(str(path))  # noqa: S606
                return {"ok": True, "message": f"Запустила: {path}", "target": str(path)}

            try:
                os.startfile(resolved)  # noqa: S606
            except OSError:
                # Без shell=True: ищем исполняемый файл в PATH и запускаем списком аргументов
                exe = shutil.which(resolved)
                if not exe:
                    matches = self.find_apps(raw)
                    items = matches.get('items', [])
                    if len(items) == 1:
                        app = items[0]
                        if self._target_is_protected(app['id']) or any(name in app['name'].lower() for name in ('powershell', 'command prompt', 'командная строка', 'terminal', 'терминал')):
                            if not self._confirm_system('запустить системную программу', app['name']):
                                return {'ok': False, 'message': 'Запуск не подтверждён'}
                        os.startfile('shell:AppsFolder\\' + app['id'])
                        return {'ok': True, 'message': 'Запрос запуска отправлен: ' + app['name'], 'app_id': app['id']}
                    return {
                        "ok": False,
                        "candidates": items,
                        "message": (
                            f"Не удалось найти приложение «{resolved}». "
                            "Укажи точное имя или путь."
                        ),
                    }
                subprocess.Popen(  # noqa: S603
                    [exe],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            return {"ok": True, "message": f"Запустила: {resolved}", "target": resolved}
        except Exception as error:
            return {"ok": False, "message": f"Не удалось запустить «{resolved}»: {error}"}

    @recorded_action("system.open_path")
    def open_path(self, path: str) -> dict:
        check_cancelled()
        raw = (path or "").strip()
        if not raw:
            return {"ok": False, "message": "Путь не указан"}
        resolved = self._resolve_alias(raw)
        target = Path(os.path.expandvars(os.path.expanduser(resolved)))
        if not target.exists():
            return {"ok": False, "message": f"Путь не найден: {target}"}
        if self._path_is_protected(target) and target.is_file():
            if not self._confirm_system("открыть системный файл", str(target)):
                return {"ok": False, "message": f"Системный путь заблокирован: {target}"}
        check_cancelled()
        try:
            os.startfile(str(target))  # noqa: S606
            return {"ok": True, "message": f"Открыла: {target}", "path": str(target)}
        except Exception as error:
            return {"ok": False, "message": f"Не удалось открыть: {error}"}

    def list_dir(self, path: str) -> dict:
        raw = (path or "").strip() or "."
        target = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not target.exists():
            return {"ok": False, "message": f"Папка не найдена: {target}"}
        if not target.is_dir():
            return {"ok": False, "message": f"Это не папка: {target}"}
        try:
            entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            items = []
            for entry in entries[:80]:
                kind = "dir" if entry.is_dir() else "file"
                items.append({"name": entry.name, "kind": kind})
            more = max(0, len(entries) - 80)
            return {
                "ok": True,
                "path": str(target.resolve()),
                "items": items,
                "message": f"Элементов: {len(entries)}" + (f" (показано 80, ещё {more})" if more else ""),
            }
        except Exception as error:
            return {"ok": False, "message": f"Не удалось прочитать папку: {error}"}

    def _resolve_user_path(self, raw: str) -> Path:
        """Путь пользователя: expand-переменные/тильда, относительный → домашняя папка.

        Относительный путь не должен зависеть от cwd фонового потока OODA
        (там он непредсказуем) — якорим на домашней папке.
        """
        target = Path(os.path.expandvars(os.path.expanduser(raw.strip())))
        if not target.is_absolute():
            target = Path.home() / target
        return target

    @recorded_action("system.create_dir")
    def create_dir(self, path: str) -> dict:
        """Создать папку. Неразрушающее действие: существующая — не ошибка."""
        raw = (path or "").strip()
        if not raw:
            return {"ok": False, "message": "Путь не указан"}
        target = self._resolve_user_path(raw)
        if self._path_is_protected(target):
            return {"ok": False, "message": f"Создание в системной папке запрещено: {target}"}
        try:
            if target.exists():
                if target.is_dir():
                    return {"ok": True, "message": f"Папка уже существует: {target}",
                            "path": str(target)}
                return {"ok": False, "message": f"Здесь уже есть файл: {target}"}
            target.mkdir(parents=True, exist_ok=True)
            return {"ok": True, "message": f"Создала папку: {target}", "path": str(target)}
        except Exception as error:
            return {"ok": False, "message": f"Не удалось создать папку: {error}"}

    @recorded_action("system.create_file")
    def create_file(self, path: str, content: str = "") -> dict:
        """Создать текстовый файл. Существующий файл НЕ перезаписываем:
        без этого «создай файл с сайтом» мог затереть чужие данные."""
        raw = (path or "").strip()
        if not raw:
            return {"ok": False, "message": "Путь не указан"}
        target = self._resolve_user_path(raw)
        if self._path_is_protected(target):
            return {"ok": False, "message": f"Запись в системную папку запрещена: {target}"}
        try:
            if target.exists():
                return {"ok": False,
                        "message": f"Файл уже существует — не перезаписываю: {target}"}
            target.parent.mkdir(parents=True, exist_ok=True)
            encoded = str(content or '').encode('utf-8')
            with target.open('xb') as stream:
                stream.write(encoded)
            actual = target.read_bytes()
            if actual != encoded:
                raise OSError('Содержимое после записи не совпало')
            return {"ok": True, "message": f"Создала файл: {target}", "path": str(target),
                    'sha256': hashlib.sha256(actual).hexdigest(), 'bytes': len(actual)}
        except Exception as error:
            return {"ok": False, "message": f"Не удалось создать файл: {error}"}

    def _expand(self, path: str) -> Path:
        return Path(os.path.expandvars(os.path.expanduser(path.strip())))

    def find_apps(self, query: str) -> dict:
        check_cancelled()
        try:
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                '[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress'],
                capture_output=True, text=True, encoding='utf-8-sig', timeout=10,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True)
            rows = json.loads(result.stdout or '[]')
            rows = rows if isinstance(rows, list) else [rows]
            key = normalize_key(query)
            exact = [r for r in rows if normalize_key(r.get('Name', '')) == key]
            matches = exact or [r for r in rows if key in normalize_key(r.get('Name', ''))]
            return {'ok': True, 'items': [{'name': r['Name'], 'id': r['AppID']} for r in matches[:20]]}
        except (OSError, ValueError, subprocess.SubprocessError):
            return {'ok': False, 'message': 'Каталог установленных приложений недоступен; это не означает, что программы нет.'}

    def search_files(self, query: str, root: str = '') -> dict:
        from core.task_files import search_files
        roots = [self._resolve_user_path(root)] if root else [Path.home() / name for name in ('Desktop', 'Documents', 'Downloads', 'OneDrive/Desktop', 'OneDrive/Documents')]
        return search_files(query, roots)

    def read_file(self, path: str) -> dict:
        try:
            return self.text_files.read(path)
        except (OSError, ValueError) as error:
            return {'ok': False, 'message': str(error)}

    @recorded_action('system.write_file')
    def write_file(self, path: str, content: str, expected_sha256: str = '') -> dict:
        try:
            return self.text_files.write(path, content, expected_sha256)
        except (OSError, ValueError) as error:
            return {'ok': False, 'message': str(error)}

    def verify_file(self, path: str, detailed: bool = False, animated: bool = False) -> dict:
        try:
            return self.text_files.verify(path, detailed=detailed, animated=animated)
        except (OSError, ValueError) as error:
            return {'ok': False, 'message': str(error)}

    @recorded_action("system.move_path")
    def move_path(self, source: str, destination: str) -> dict:
        check_cancelled()
        src = self._expand(source)
        dst = self._expand(destination)
        if not src.exists():
            return {"ok": False, "message": f"Источник не найден: {src}"}
        action = (
            "перенести системный путь"
            if self._path_is_protected(src) or self._path_is_protected(dst)
            else "перенести"
        )
        if not self._confirm_destructive(action, f"{src} → {dst}"):
            return {"ok": False, "message": "Перенос отклонён."}
        check_cancelled()
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            result = shutil.move(str(src), str(dst))
            return {"ok": True, "message": f"Перенесла: {result}", "path": result}
        except Exception as error:
            return {"ok": False, "message": f"Не удалось перенести: {error}"}

    @recorded_action("system.copy_path")
    def copy_path(self, source: str, destination: str) -> dict:
        check_cancelled()
        src = self._expand(source)
        dst = self._expand(destination)
        if not src.exists():
            return {"ok": False, "message": f"Источник не найден: {src}"}
        if self._path_is_protected(src) or self._path_is_protected(dst):
            if not self._confirm_system("копировать системный путь", f"{src} → {dst}"):
                return {"ok": False, "message": "Системное копирование отклонено."}
        if dst.exists() and not self._confirm_destructive(
            "перезаписать при копировании", str(dst),
        ):
            return {"ok": False, "message": f"Копирование отклонено: цель существует ({dst})."}
        check_cancelled()
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                result = shutil.copytree(str(src), str(dst), dirs_exist_ok=True)
            else:
                result = shutil.copy2(str(src), str(dst))
            return {"ok": True, "message": f"Скопировала: {result}", "path": str(result)}
        except Exception as error:
            return {"ok": False, "message": f"Не удалось скопировать: {error}"}

    @recorded_action("system.delete_path")
    def delete_path(self, path: str) -> dict:
        check_cancelled()
        target = self._expand(path)
        if not target.exists():
            return {"ok": False, "message": f"Не найдено: {target}"}
        # Удаление необратимо — подтверждение требуется всегда
        action = "удалить системный путь" if self._path_is_protected(target) else "удалить"
        if not self._confirm_destructive(action, str(target)):
            return {"ok": False, "message": f"Удаление отклонено: {target}"}
        check_cancelled()
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            return {"ok": True, "message": f"Удалила: {target}", "path": str(target)}
        except Exception as error:
            return {"ok": False, "message": f"Не удалось удалить: {error}"}
